"""
Slack Client Utilities

Handles Slack API interactions including posting messages and user lookups.
"""
import re
from functools import lru_cache
from typing import Optional, Dict, Any, Protocol

import httpx

from .config import get_settings

SLACK_FILES_READ_SCOPE = "files:read"


class SlackIdentityLookupError(RuntimeError):
    """Raised when Slack cannot provide a trustworthy member identity."""


class SlackApiResponse(Protocol):
    """Common response surface implemented by SlackResponse and test doubles."""

    def get(self, key: str, default: Any = None) -> Any:
        ...


# Lazy-loaded Slack client
_slack_client = None


def get_slack_client():
    """Get the Slack WebClient instance."""
    global _slack_client
    if _slack_client is None:
        from slack_sdk import WebClient
        
        settings = get_settings()
        # Bound synchronous calls so durable outbox leases can fence every
        # in-flight Slack mutation until its worker thread has drained.
        _slack_client = WebClient(token=settings.SLACK_BOT_TOKEN, timeout=30)
        print("🔌 Slack client initialized")
    
    return _slack_client


# Cache for bot user ID
_bot_user_id = None


@lru_cache(maxsize=1)
def get_slack_app_identity() -> Dict[str, str]:
    """Return the non-secret identity bound to Roo's configured Slack token."""
    response = get_slack_client().auth_test()
    if response.get("ok") is not True:
        raise SlackIdentityLookupError("Slack auth.test did not succeed")
    identity = {
        "team_id": str(response.get("team_id") or "").strip(),
        "bot_id": str(response.get("bot_id") or "").strip(),
        "user_id": str(response.get("user_id") or "").strip(),
    }
    if any(not value for value in identity.values()):
        raise SlackIdentityLookupError(
            "Slack auth.test did not return team_id, bot_id, and user_id"
        )
    return identity


def get_bot_user_id() -> str:
    """Get Roo's own Slack user ID via auth.test.
    
    This is cached to avoid repeated API calls.
    """
    global _bot_user_id
    if _bot_user_id is None:
        _bot_user_id = get_slack_app_identity()["user_id"]
        print("🤖 Bot identity loaded")
    return _bot_user_id


def bind_article_price_message(
    response: SlackApiResponse,
    *,
    blocks: list,
    text: str,
    channel: str,
    thread_ts: Optional[str],
    message_ts: Optional[str] = None,
) -> None:
    """Record a price card's verified Slack origin after posting or updating it."""
    from .content_factory_pricing import bind_confirmation_card, confirmation_tokens

    if not confirmation_tokens(blocks):
        return
    actual_channel = response.get("channel")
    actual_ts = response.get("ts")
    if (
        response.get("ok") is not True
        or actual_channel != channel
        or not isinstance(actual_ts, str) or not actual_ts
        or (message_ts is not None and actual_ts != message_ts)
    ):
        raise ValueError("Slack could not verify the article price confirmation's message.")
    actual_thread = thread_ts or actual_ts
    returned_message = response.get("message") or {}
    if returned_message.get("thread_ts") and returned_message["thread_ts"] != actual_thread:
        raise ValueError("Slack returned a different article confirmation thread.")
    delivered_message = None
    if "text" in returned_message and "blocks" in returned_message:
        delivered_message = returned_message
    elif response.get("text") is not None and response.get("blocks") is not None:
        delivered_message = {"text": response.get("text"), "blocks": response.get("blocks")}
    bind_confirmation_card(
        blocks, text=text, delivered_message=delivered_message,
        workspace_id=get_slack_app_identity()["team_id"],
        channel_id=actual_channel, thread_ts=actual_thread, message_ts=actual_ts,
    )


def read_article_price_message(origin: dict) -> dict:
    """Read the exact bot-owned Slack source; click payloads/digests are not proof."""
    identity = get_slack_app_identity()
    if identity["team_id"] != origin["workspace_id"]:
        raise ValueError("The article confirmation belongs to a different workspace.")
    client = get_slack_client()
    kwargs = {
        "channel": origin["channel_id"], "oldest": origin["message_ts"],
        "latest": origin["message_ts"], "inclusive": True, "limit": 2,
    }
    if origin["thread_ts"] == origin["message_ts"]:
        response = client.conversations_history(**kwargs)
    else:
        response = client.conversations_replies(ts=origin["thread_ts"], **kwargs)
    matches = [
        message for message in response.get("messages", [])
        if message.get("ts") == origin["message_ts"]
    ]
    if response.get("ok") is not True or len(matches) != 1:
        raise ValueError("The original article confirmation message is unavailable.")
    message = matches[0]
    if (
        message.get("user") != identity["user_id"]
        or (message.get("thread_ts") or message.get("ts")) != origin["thread_ts"]
    ):
        raise ValueError("The original article confirmation source could not be verified.")
    return message


def post_message(
    channel: str,
    text: str,
    thread_ts: Optional[str] = None,
    redact_logs: bool = False,
    _redact_destination: bool = False,
    **kwargs
) -> SlackApiResponse:
    """
    Post a message to a Slack channel or thread.
    
    Args:
        channel: Channel ID
        text: Message text
        thread_ts: Thread timestamp (for replies)
        **kwargs: Additional Slack API parameters
    
    Returns:
        Slack API response
    """
    client = get_slack_client()
    from .content_factory_pricing import confirmation_tokens
    if confirmation_tokens(kwargs.get("blocks") or []):
        # Keep the fallback quote text stable when Slack returns the message.
        kwargs["parse"] = "none"
        kwargs["mrkdwn"] = False
    
    try:
        response = client.chat_postMessage(
            channel=channel,
            text=text,
            thread_ts=thread_ts,
            unfurl_links=False,
            unfurl_media=False,
            **kwargs
        )
        bind_article_price_message(
            response, text=text, blocks=kwargs.get("blocks") or [], channel=channel, thread_ts=thread_ts,
        )
        
        if response.get("ok"):
            destination_type = "dm" if str(channel).startswith("D") else "channel"
            print(
                "✅ Slack message posted "
                f"destination_type={destination_type} in_thread={bool(thread_ts)}"
            )
        else:
            print("❌ Slack message failed reason_code=slack_api_error")
        
        return response
        
    except Exception as e:
        print(f"❌ Slack message failed error_type={e.__class__.__name__}")
        raise


def post_ephemeral(
    channel: str,
    user: str,
    text: str,
    thread_ts: Optional[str] = None,
    redact_logs: bool = False,
    **kwargs,
) -> SlackApiResponse:
    """Post a private message visible only to one member in a Slack channel."""
    client = get_slack_client()

    try:
        response = client.chat_postEphemeral(
            channel=channel,
            user=user,
            text=text,
            thread_ts=thread_ts,
            **kwargs,
        )
        if response.get("ok"):
            print(
                "✅ Private Slack message posted "
                f"destination_type={'dm' if str(channel).startswith('D') else 'channel'} "
                f"in_thread={bool(thread_ts)}"
            )
        else:
            print("❌ Private Slack message failed reason_code=slack_api_error")
        return response
    except Exception as exc:
        print(f"❌ Slack private post error: error_type={exc.__class__.__name__}")
        raise


def delete_message(channel: str, message_ts: str) -> Dict[str, Any]:
    """Delete a message previously posted by Roo's bot token."""

    client = get_slack_client()
    try:
        response = client.chat_delete(channel=channel, ts=message_ts)
        if response.get("ok"):
            print("✅ Roo message deleted")
        else:
            print(
                "❌ Failed to delete Roo message: "
                f"error={response.get('error', 'unknown')}"
            )
        return response
    except Exception as exc:
        print(f"❌ Slack delete error: error_type={exc.__class__.__name__}")
        raise


def upload_file(
    channel: str,
    content: str | bytes,
    filename: str,
    title: Optional[str] = None,
    thread_ts: Optional[str] = None,
    initial_comment: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Upload an in-memory text or binary file to Slack.

    Requires the Slack bot token to have the files:write scope.
    """
    client = get_slack_client()

    try:
        # Binary images/workbooks use the SDK file path; content is for text.
        payload = {"file": content} if isinstance(content, bytes) else {"content": content}
        response = client.files_upload_v2(
            channel=channel,
            **payload,
            filename=filename,
            title=title or filename,
            thread_ts=thread_ts,
            initial_comment=initial_comment,
        )

        if response.get("ok"):
            print(
                "✅ Slack file uploaded "
                f"destination_type={'dm' if str(channel).startswith('D') else 'channel'} "
                f"in_thread={bool(thread_ts)}"
            )
        else:
            print("❌ Failed to upload file: reason_code=slack_api_error")

        return response

    except Exception as e:
        print(f"❌ Slack file upload error: error_type={e.__class__.__name__}")
        raise


class ThreadMessages(list[dict]):
    """Slack thread messages with pagination completeness metadata."""

    def __init__(self, messages=(), *, complete: bool = True):
        super().__init__(messages)
        self.complete = complete


def get_thread_messages(
    channel: str,
    thread_ts: str,
    *,
    max_pages: int | None = 10,
    authors_only: bool = False,
    include_metadata: bool = False,
    before_ts: Optional[str] = None,
) -> list[dict]:
    """
    Retrieve all messages in a Slack thread for context.
    
    Args:
        channel: Channel ID
        thread_ts: Thread timestamp (parent message ts)
    
    Returns:
        List of message dicts with 'user', 'text', 'ts', and 'bot_id'
    """
    client = get_slack_client()
    
    try:
        messages = []
        cursor = ""
        seen_cursors: set[str] = set()
        pages_read = 0
        while max_pages is None or pages_read < max(1, max_pages):
            pages_read += 1
            request = {
                "channel": channel,
                "ts": thread_ts,
                "limit": 50,
            }
            if before_ts:
                request["latest"] = before_ts
            if include_metadata:
                request["include_all_metadata"] = True
            if cursor:
                request["cursor"] = cursor
            response = {}
            for _attempt in range(2):
                try:
                    response = client.conversations_replies(**request)
                except Exception:
                    continue
                if response.get("ok"):
                    break
            if not response.get("ok"):
                print(f"⚠️ Thread history page failed after {pages_read} pages")
                return ThreadMessages(messages, complete=False)
            page = response.get("messages")
            if not isinstance(page, list):
                return ThreadMessages(messages, complete=False)
            for msg in page:
                messages.append({
                    "user": msg.get("user", ""),
                    "ts": msg.get("ts", ""),
                    "thread_ts": msg.get("thread_ts"),
                    "subtype": msg.get("subtype"),
                    "bot_id": msg.get("bot_id"),
                    "app_id": msg.get("app_id"),
                    **({"edited": msg["edited"]} if msg.get("edited") else {}),
                    "is_bot": bool(msg.get("bot_id") or msg.get("bot_profile")),
                    **({} if authors_only else {"text": msg.get("text", ""), "files": msg.get("files", [])}),
                    **({
                        "client_msg_id": msg.get("client_msg_id"),
                        "metadata": msg.get("metadata"),
                    } if include_metadata else {}),
                })
            response_metadata = response.get("response_metadata")
            if response_metadata is not None and not isinstance(response_metadata, dict):
                return ThreadMessages(messages, complete=False)
            next_cursor = (response_metadata or {}).get("next_cursor", "")
            if not isinstance(next_cursor, str) or next_cursor in seen_cursors:
                return ThreadMessages(messages, complete=False)
            if not next_cursor:
                if response.get("has_more"):
                    return ThreadMessages(messages, complete=False)
                print(f"📜 Retrieved {len(messages)} messages from thread")
                return ThreadMessages(messages, complete=True)
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        print(
            f"⚠️ Thread history exceeded {max_pages} pages; "
            f"keeping {len(messages)} messages as incomplete"
        )
        return ThreadMessages(messages, complete=False)
        
    except Exception as e:
        print(f"❌ Thread history failed error_type={e.__class__.__name__}")
        return ThreadMessages(complete=False)


def get_recent_channel_messages(
    channel: str,
    *,
    before_ts: Optional[str] = None,
    limit: int = 50,
    lookback_hours: int = 24,
) -> list[dict]:
    """Retrieve a bounded slice of channel history before an anchor message.

    Slack returns history newest-first; callers receive chronological order.
    This helper performs one on-demand read and never crawls other channels.
    """
    client = get_slack_client()
    bounded_limit = min(max(int(limit or 50), 1), 100)
    oldest = None
    try:
        if before_ts and lookback_hours > 0:
            oldest = str(max(float(before_ts) - (lookback_hours * 60 * 60), 0.0))
    except (TypeError, ValueError):
        oldest = None

    kwargs: Dict[str, Any] = {
        "channel": channel,
        "limit": bounded_limit,
        "inclusive": False,
        "include_all_metadata": True,
    }
    if before_ts:
        kwargs["latest"] = before_ts
    if oldest:
        kwargs["oldest"] = oldest

    try:
        response = client.conversations_history(**kwargs)
        if not response.get("ok"):
            return []
        messages = [_normalize_slack_message(message) for message in response.get("messages", [])]
        messages.reverse()
        print(f"📚 Retrieved {len(messages)} recent Slack messages")
        return messages
    except Exception as exc:
        retry_after = _slack_retry_after(exc)
        if retry_after:
            print(
                "⚠️ Slack channel history rate limited; "
                f"retry after {retry_after}s"
            )
        else:
            print(
                "❌ Channel history failed "
                f"error_type={exc.__class__.__name__}"
            )
        return []


def _normalize_slack_message(message: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **({"edited": message["edited"]} if message.get("edited") else {}),
        "user": message.get("user", ""),
        "text": message.get("text", ""),
        "ts": message.get("ts", ""),
        "thread_ts": message.get("thread_ts"),
        "subtype": message.get("subtype"),
        "bot_id": message.get("bot_id"),
        "app_id": message.get("app_id"),
        "is_bot": bool(message.get("bot_id") or message.get("bot_profile")),
        "files": message.get("files", []),
        "reply_count": int(message.get("reply_count") or 0),
    }


def _slack_retry_after(exc: Exception) -> Optional[str]:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers:
        value = headers.get("Retry-After") or headers.get("retry-after")
        if value:
            return str(value)
    return None


def get_message(
    channel: str, message_ts: str, *, raise_on_error: bool = False
) -> Optional[Dict[str, Any]]:
    """Retrieve a single Slack message by timestamp."""
    client = get_slack_client()

    try:
        response = client.conversations_history(
            channel=channel,
            latest=message_ts,
            oldest=message_ts,
            inclusive=True,
            limit=1,
            include_all_metadata=True,
        )

        if response.get("ok"):
            messages = response.get("messages", [])
            if messages:
                return messages[0]

        elif raise_on_error:
            raise RuntimeError("Slack message history request failed")
        return None

    except Exception as e:
        if raise_on_error:
            raise
        print(f"❌ Slack message lookup failed error_type={e.__class__.__name__}")
        return None


def get_file_info(file_id: str) -> Dict[str, Any]:
    """
    Get full Slack file metadata.

    Requires the Slack bot token to have the files:read scope.
    """
    client = get_slack_client()

    try:
        response = client.files_info(file=file_id)
        if response.get("ok"):
            return response.get("file", {})
        error = response.get("error") or "unknown_error"
        raise RuntimeError(f"Slack files.info failed: {error}")
    except Exception as e:
        print(f"❌ Slack file info failed error_type={e.__class__.__name__}")
        raise


def download_file_bytes(file: Dict[str, Any]) -> bytes:
    """
    Download a private Slack file using the bot token.

    Requires files:read and a file object with url_private_download/url_private.
    If Slack Connect requires a metadata refresh, pass the file through files.info first.
    """
    resolved_file = dict(file or {})
    file_id = str(resolved_file.get("id") or "").strip()
    if resolved_file.get("file_access") == "check_file_info" and file_id:
        resolved_file = get_file_info(file_id)

    url = (
        resolved_file.get("url_private_download")
        or resolved_file.get("url_private")
        or ""
    )
    if not url and file_id:
        resolved_file = get_file_info(file_id)
        url = (
            resolved_file.get("url_private_download")
            or resolved_file.get("url_private")
            or ""
        )

    if not url:
        raise ValueError("Slack file is missing url_private_download/url_private")

    settings = get_settings()
    try:
        response = httpx.get(
            url,
            headers={"Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}"},
            timeout=30.0,
        )
        if _looks_like_slack_file_auth_redirect(response):
            _raise_slack_file_download_permission_error(file_id, response)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        response = exc.response
        if _looks_like_slack_file_auth_redirect(response):
            _raise_slack_file_download_permission_error(file_id, response)
        raise
    return response.content


def _looks_like_slack_file_auth_redirect(response: httpx.Response) -> bool:
    if getattr(response, "status_code", 200) not in {301, 302, 303, 307, 308}:
        return False
    location = str(response.headers.get("location") or "").lower()
    return "slack.com" in location and "redir=" in location


def _raise_slack_file_download_permission_error(file_id: str, response: httpx.Response) -> None:
    location = str(response.headers.get("location") or "").strip()
    scope_hint = ""
    if file_id:
        try:
            get_file_info(file_id)
        except Exception as exc:
            text = str(exc)
            if "missing_scope" in text and SLACK_FILES_READ_SCOPE in text:
                scope_hint = f" Slack reported missing `{SLACK_FILES_READ_SCOPE}`."
    raise RuntimeError(
        "Slack redirected the private file download instead of returning file bytes."
        f"{scope_hint} Add the `{SLACK_FILES_READ_SCOPE}` bot scope to the Roo Slack app, "
        "reinstall it to the workspace, update `SLACK_BOT_TOKEN` if Slack rotates it, "
        "and restart Roo."
        + (f" Redirect location: {location}" if location else "")
    )


@lru_cache(maxsize=100)
def get_user_info(user_id: str) -> Dict[str, Any]:
    """
    Get user information from Slack.

    Results are cached to avoid repeated API calls.
    """
    client = get_slack_client()

    try:
        response = client.users_info(user=user_id)

        if response.get("ok"):
            user = response["user"]
            profile = user.get("profile", {})

            return {
                "id": user_id,
                "name": user.get("name", ""),
                "real_name": user.get("real_name", profile.get("real_name", "")),
                "display_name": profile.get("display_name", ""),
                "email": profile.get("email", ""),
                "image_192": profile.get("image_192", ""),  # 192x192 avatar
                "image_512": profile.get("image_512", ""),  # 512x512 avatar
            }

        return {"id": user_id, "name": "Unknown"}

    except Exception as e:
        print(f"❌ User lookup failed error_type={e.__class__.__name__}")
        return {"id": user_id, "name": "Unknown"}


def get_display_name(user_id: str) -> str:
    """Get the best display name for a user."""
    info = get_user_info(user_id)
    return (
        info.get("display_name") or 
        info.get("real_name") or 
        info.get("name") or 
        "Unknown"
    )


def open_dm(
    user_id: str,
    *,
    raise_on_error: bool = False,
    redact_logs: bool = False,
) -> Optional[str]:
    """Open a DM channel with a user."""
    client = get_slack_client()
    
    try:
        response = client.conversations_open(users=user_id)
        if response.get("ok"):
            channel = response.get("channel")
            channel_id = (
                str(channel.get("id") or "").strip()
                if isinstance(channel, dict)
                else ""
            )
            if re.fullmatch(r"D[A-Z0-9]+", channel_id):
                return channel_id
            print("❌ Slack conversations.open returned a non-DM channel")
        return None
    except Exception as e:
        print(f"❌ Slack DM channel open failed error_type={e.__class__.__name__}")
        if raise_on_error:
            raise
        return None


def send_dm(
    user_id: str,
    text: str,
    *,
    raise_on_error: bool = False,
    redact_logs: bool = False,
    **kwargs,
) -> Optional[SlackApiResponse]:
    """Send a direct message to a user."""
    dm_channel = open_dm(
        user_id,
        raise_on_error=raise_on_error,
        redact_logs=redact_logs,
    )
    if dm_channel:
        return post_message(
            dm_channel,
            text,
            redact_logs=redact_logs,
            _redact_destination=True,
            **kwargs,
        )
    if raise_on_error:
        raise RuntimeError("Slack did not return a direct-message channel")
    return None


_channel_name_cache: Dict[str, str] = {}
_channel_context_cache: Dict[str, Dict[str, Any]] = {}


def get_channel_metadata(channel_id: str):
    """Descriptive lookup status; never a requester authorization decision."""
    from .request_context import ChannelMetadata

    if not channel_id:
        return ChannelMetadata()
    cached = _channel_context_cache.get(channel_id)
    if cached is not None:
        return ChannelMetadata(status="available", name=cached.get("name") or None,
                               topic=cached.get("topic") or None, purpose=cached.get("purpose") or None)
    try:
        response = get_slack_client().conversations_info(channel=channel_id)
        if not response.get("ok"):
            error = response.get("error")
            return ChannelMetadata(status="denied" if error in {
                "missing_scope", "not_in_channel", "access_denied"} else "unavailable")
        channel = response.get("channel") or {}
        result = ChannelMetadata(status="available", name=channel.get("name") or None,
                                 topic=(channel.get("topic") or {}).get("value") or None,
                                 purpose=(channel.get("purpose") or {}).get("value") or None)
        _channel_context_cache[channel_id] = {
            "id": channel_id, "name": result.name or "", "topic": result.topic or "",
            "purpose": result.purpose or "", "is_private": bool(channel.get("is_private")),
        }
        if result.name:
            _channel_name_cache[channel_id] = result.name
        return result
    except Exception as exc:
        response = getattr(exc, "response", None)
        error = response.get("error") if response is not None else None
        return ChannelMetadata(status="denied" if error in {
            "missing_scope", "not_in_channel", "access_denied"} else "unavailable")


def get_channel_context(channel_id: str) -> Dict[str, Any]:
    """Return cached channel name/topic/purpose metadata."""
    cached = _channel_context_cache.get(channel_id)
    if cached is not None:
        return dict(cached)

    client = get_slack_client()
    try:
        response = client.conversations_info(channel=channel_id)
        if not response.get("ok"):
            return {}
        channel = response.get("channel") or {}
        context = {
            "id": channel_id,
            "name": channel.get("name") or "",
            "topic": (channel.get("topic") or {}).get("value") or "",
            "purpose": (channel.get("purpose") or {}).get("value") or "",
            "is_private": bool(channel.get("is_private")),
        }
        _channel_context_cache[channel_id] = context
        if context["name"]:
            _channel_name_cache[channel_id] = str(context["name"])
        return dict(context)
    except Exception as exc:
        print(
            "❌ Channel context lookup failed "
            f"error_type={exc.__class__.__name__}"
        )
        return {}


def get_message_permalink(channel_id: str, message_ts: str) -> Optional[str]:
    """Resolve a stable Slack link for source provenance."""
    if not channel_id or not message_ts:
        return None
    client = get_slack_client()
    try:
        response = client.chat_getPermalink(channel=channel_id, message_ts=message_ts)
        if response.get("ok"):
            return str(response.get("permalink") or "") or None
    except Exception as exc:
        print(
            "⚠️ Slack permalink lookup failed "
            f"error_type={exc.__class__.__name__}"
        )
    return None


def get_channel_name(channel_id: str) -> Optional[str]:
    """Get channel name by ID using conversations.info.

    Successful lookups are cached for the process lifetime (channel renames are
    rare); failures are not cached so transient Slack errors can recover.
    """
    cached = _channel_name_cache.get(channel_id)
    if cached:
        return cached

    return str(get_channel_context(channel_id).get("name") or "") or None


@lru_cache(maxsize=10)
def get_channel_id(channel_name: str) -> Optional[str]:
    """Get channel ID by name."""
    client = get_slack_client()
    target_name = channel_name.lstrip('#')
    
    try:
        # Check public and private channels, with pagination
        cursor = None
        while True:
            result = client.conversations_list(
                types="public_channel,private_channel",
                limit=1000,
                cursor=cursor
            )
            
            for channel in result["channels"]:
                if channel["name"] == target_name:
                    print(f"✅ Found channel #{target_name}")
                    return channel["id"]
            
            cursor = result.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break
                
        print(f"⚠️ Channel #{target_name} not found")
        return None
        
    except Exception as e:
        print(
            "❌ Slack channel lookup failed "
            f"error_type={e.__class__.__name__}"
        )
        return None

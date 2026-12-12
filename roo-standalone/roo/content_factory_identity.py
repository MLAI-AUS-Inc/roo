from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, Optional


CONTENT_FACTORY_STALE_ACTION_TEXT = (
    "This action came from an older or incomplete message and can't be resumed safely. Ask Roo again."
)


class ContentFactoryIdentityResolutionError(ValueError):
    """Raised when a Content Factory action identity cannot be resolved safely."""


class ContentFactoryWorkflowVerificationUnavailable(RuntimeError):
    """The backend could not verify workflow ownership at this time."""


@dataclass(frozen=True)
class ResolvedContentFactoryIdentity:
    requested_by_slack_user_id: str
    effective_slack_user_id: str
    source: str
    is_delegated: bool


def clean_slack_user_id(raw_value: Any) -> Optional[str]:
    value = str(raw_value or "").strip()
    if not value:
        return None
    match = re.fullmatch(r"<@([A-Z0-9]+)>", value)
    if match:
        return match.group(1)
    return value


def is_delegated_content_factory_request(
    requested_by_slack_user_id: Optional[str],
    effective_slack_user_id: Optional[str],
) -> bool:
    requested_by = str(requested_by_slack_user_id or "").strip()
    effective = str(effective_slack_user_id or "").strip()
    return bool(requested_by and effective and requested_by != effective)


def resolve_content_factory_identity_context(
    *,
    requester_slack_user_id: Optional[str],
    requested_by_slack_user_id: Optional[str] = None,
    effective_slack_user_id: Optional[str] = None,
) -> ResolvedContentFactoryIdentity:
    requested_by = (
        clean_slack_user_id(requested_by_slack_user_id)
        or clean_slack_user_id(requester_slack_user_id)
        or clean_slack_user_id(effective_slack_user_id)
    )
    effective = clean_slack_user_id(effective_slack_user_id) or requested_by
    if not requested_by or not effective:
        raise ValueError("Both requested_by_slack_user_id and effective_slack_user_id must resolve to non-empty values.")
    return ResolvedContentFactoryIdentity(
        requested_by_slack_user_id=requested_by,
        effective_slack_user_id=effective,
        source="runtime",
        is_delegated=is_delegated_content_factory_request(requested_by, effective),
    )


def build_content_factory_identity_payload(
    *,
    requested_by_slack_user_id: Optional[str],
    effective_slack_user_id: Optional[str],
    **extra: Any,
) -> dict[str, Any]:
    identity = resolve_content_factory_identity_context(
        requester_slack_user_id=None,
        requested_by_slack_user_id=requested_by_slack_user_id,
        effective_slack_user_id=effective_slack_user_id,
    )
    payload = dict(extra)
    payload["requested_by_slack_user_id"] = identity.requested_by_slack_user_id
    payload["effective_slack_user_id"] = identity.effective_slack_user_id
    return payload


def resolve_content_factory_thread_identity(
    *,
    thread_context: Optional[Mapping[str, Any]] = None,
) -> Optional[ResolvedContentFactoryIdentity]:
    resolved_thread_context = thread_context if isinstance(thread_context, Mapping) else {}

    requested_by = clean_slack_user_id(resolved_thread_context.get("requested_by_slack_user_id"))
    effective = clean_slack_user_id(resolved_thread_context.get("effective_slack_user_id"))
    if bool(requested_by) != bool(effective):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    if not requested_by or not effective:
        return None
    return ResolvedContentFactoryIdentity(
        requested_by_slack_user_id=requested_by,
        effective_slack_user_id=effective,
        source="thread_context",
        is_delegated=is_delegated_content_factory_request(requested_by, effective),
    )


def resolve_content_factory_action_identity(
    *,
    value_data: Optional[dict[str, Any]] = None,
    thread_context: Optional[Mapping[str, Any]] = None,
) -> ResolvedContentFactoryIdentity:
    resolved_value_data = value_data if isinstance(value_data, dict) else {}
    explicit_requested_by = clean_slack_user_id(
        resolved_value_data.get("requested_by_slack_user_id")
    )
    explicit_effective = clean_slack_user_id(
        resolved_value_data.get("effective_slack_user_id")
    )
    legacy_slack_user_id = clean_slack_user_id(resolved_value_data.get("slack_user_id"))

    # Saved workflow identity takes precedence over callback claims.
    # Reject partial saved identity rather than falling back to the payload.
    thread_identity = resolve_content_factory_thread_identity(
        thread_context=thread_context,
    )

    # The pinned backend's legacy publish button sends the original requester
    # plus ``slack_user_id`` for the effective run owner. Accept that shape only
    # when both values match an independently saved workflow identity.
    if explicit_requested_by and not explicit_effective and legacy_slack_user_id:
        if thread_identity is None:
            # A signed requester may establish a non-delegated identity when
            # the backend's two legacy fields are equal. Unequal claims always
            # require independently saved workflow identity.
            if explicit_requested_by != legacy_slack_user_id:
                raise ContentFactoryIdentityResolutionError(
                    CONTENT_FACTORY_STALE_ACTION_TEXT
                )
            return ResolvedContentFactoryIdentity(
                requested_by_slack_user_id=explicit_requested_by,
                effective_slack_user_id=legacy_slack_user_id,
                source="legacy_backend_button",
                is_delegated=False,
            )
        if (
            explicit_requested_by != thread_identity.requested_by_slack_user_id
            or legacy_slack_user_id != thread_identity.effective_slack_user_id
        ):
            raise ContentFactoryIdentityResolutionError(
                CONTENT_FACTORY_STALE_ACTION_TEXT
            )
        return thread_identity

    if bool(explicit_requested_by) != bool(explicit_effective):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)

    if thread_identity is not None:
        if (
            explicit_requested_by
            and (
                explicit_requested_by != thread_identity.requested_by_slack_user_id
                or explicit_effective != thread_identity.effective_slack_user_id
            )
        ):
            raise ContentFactoryIdentityResolutionError(
                CONTENT_FACTORY_STALE_ACTION_TEXT
            )

        if legacy_slack_user_id and legacy_slack_user_id not in {
            thread_identity.requested_by_slack_user_id,
            thread_identity.effective_slack_user_id,
        }:
            raise ContentFactoryIdentityResolutionError(
                CONTENT_FACTORY_STALE_ACTION_TEXT
            )

        return thread_identity

    if explicit_requested_by and explicit_effective:
        return ResolvedContentFactoryIdentity(
            requested_by_slack_user_id=explicit_requested_by,
            effective_slack_user_id=explicit_effective,
            source="payload",
            is_delegated=is_delegated_content_factory_request(
                explicit_requested_by,
                explicit_effective,
            ),
        )

    if legacy_slack_user_id:
        return ResolvedContentFactoryIdentity(
            requested_by_slack_user_id=legacy_slack_user_id,
            effective_slack_user_id=legacy_slack_user_id,
            source="legacy_slack_user_id",
            is_delegated=False,
        )
    raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)


def resolve_content_factory_callback_location(
    *, value_data: Mapping[str, Any], channel_id: Optional[str], thread_ts: Optional[str],
) -> tuple[str, str]:
    """Bind callback claims to the signed Slack message's workflow location."""
    if not channel_id or not thread_ts:
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    if (
        value_data.get("channel_id") not in (None, "", channel_id)
        or value_data.get("thread_ts") not in (None, "", thread_ts)
    ):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    return channel_id, thread_ts


async def verify_content_factory_publish_job(
    client: Any,
    *,
    identity: ResolvedContentFactoryIdentity,
    job_id: Optional[str],
    channel_id: str,
    thread_ts: str,
    domain: Optional[str] = None,
) -> dict[str, Any]:
    """Independently resolve a source job before any callback side effects."""
    from .content_factory_progress import normalize_content_factory_domain

    # The caller must authorize this identity first. resolve-thread echoes its
    # effective-user input; only the saved workflow or runtime delegation gate
    # may establish the target, never that echoed response field.
    if not all((channel_id, thread_ts, identity.requested_by_slack_user_id)):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    try:
        resolution = await client.resolve_content_thread(
            slack_user_id=identity.requested_by_slack_user_id,
            slack_channel_id=channel_id,
            slack_thread_ts=thread_ts,
            requested_action="publish_pr",
            domain=domain,
        )
    except Exception as exc:
        raise ContentFactoryWorkflowVerificationUnavailable from exc

    if not isinstance(resolution, dict):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    resolved_requester = clean_slack_user_id(resolution.get("requested_by_slack_user_id"))
    resolved_domain = resolution.get("domain")
    if (
        resolution.get("resolution") not in {"ready", "in_progress"}
        or not isinstance(resolution.get("job_id"), str)
        or not resolution["job_id"].strip()
        or (job_id and resolution["job_id"] != job_id)
        or (resolved_requester and resolved_requester != identity.requested_by_slack_user_id)
        or (identity.is_delegated and not resolved_requester)
        or not isinstance(resolved_domain, str)
        or not normalize_content_factory_domain(resolved_domain)
        or (domain and normalize_content_factory_domain(domain) != normalize_content_factory_domain(resolved_domain))
    ):
        raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    if resolution["resolution"] == "in_progress":
        child_id = resolution.get("promoted_publish_job_id")
        if not isinstance(child_id, str) or not child_id.strip() or child_id == resolution["job_id"]:
            raise ContentFactoryIdentityResolutionError(CONTENT_FACTORY_STALE_ACTION_TEXT)
    return resolution

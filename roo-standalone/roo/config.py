"""
Roo Standalone Configuration

Pydantic Settings for environment-based configuration.
"""
import hmac
import re
from typing import ClassVar, Literal, Optional
from urllib.parse import urlparse
from uuid import UUID
from zoneinfo import ZoneInfo
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PRODUCTION_MUTATION_BACKEND_AUTHORITIES = frozenset(
    {
        ("https", "api.mlai.au", 443),
        ("http", "10.126.0.2", 80),
        ("http", "10.126.0.2", 8000),
    }
)


def backend_authority(url: str) -> tuple[str, str, int] | None:
    """Return a canonical root authority, or None for an unsafe backend URL."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname.lower(), port


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    PUBLIC_DEFAULT_SKILLS: ClassVar[frozenset[str]] = frozenset(
        {
            "committee-candidate-emails",
            "company-context-lookup",
            "connect-users",
            "content-factory",
            "healthhack",
            "linear-meeting-actions",
            "linear-channel-issues",
            "luma-events",
            "mlai-data-query",
            "mlai-points",
            "reconciliation-report",
            "start-here-introductions",
            "tone-of-voice",
            "watt-the-hack",
        }
    )
    PRIVATE_SKILLS: ClassVar[frozenset[str]] = frozenset(
        {"admin-actions", "admin-brain", "org-memory"}
    )
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )
    
    # Slack
    # Shared with mlai-backend; empty configuration disables Points Admin management.
    POINTS_SUPER_ADMIN_SLACK_ID: str = ""
    POINTS_SUPER_ADMIN_SLACK_TEAM_ID: str = ""
    SLACK_BOT_TOKEN: Optional[str] = None
    SLACK_SIGNING_SECRET: Optional[str] = None
    ROO_MANUAL_TIME_SLACK_WORKSPACE_ID: str = ""
    ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID: str = ""
    ROO_MANUAL_TIME_CHAT_ORIGIN: str = ""
    # Tagged "@Roo points for ..." claims that ask only for what is missing.
    # Needs the manual-time settings above. Off until the Slack pilot.
    ROO_POINTS_CLAIMS_ENABLED: bool = False
    ROO_POINTS_CLAIM_MODEL: str = ""  # Empty uses the OpenAI router model or the OpenAI default.
    ROO_POINTS_CLAIM_TIMEOUT_SECONDS: float = 4.0
    SLACK_REQUEST_MAX_AGE_SECONDS: int = 300
    SLACK_RECEIPT_TTL_SECONDS: int = 10 * 60
    SLACK_EVENT_PROCESSING_LEASE_SECONDS: int = 45
    SLACK_RECEIPTS_DB_PATH: str = "data/slack_request_receipts.db"
    SLACK_CONTEXTUAL_STATE_DB_PATH: str = "data/slack_contextual_responses.db"
    SLACK_MODERATOR_USER_TOKEN: Optional[str] = None
    SLACK_MODERATOR_USER_ID: str = ""
    SLACK_MODERATOR_TEAM_ID: str = ""

    # Signed committee mentions only. The dedicated Notion credential is a
    # file on the public app's private volume, outside the shared environment.
    COMMITTEE_AGENDA_ENABLED: bool = False
    COMMITTEE_AGENDA_SLACK_TEAM_ID: str = ""
    COMMITTEE_AGENDA_SLACK_CHANNEL_ID: str = ""
    COMMITTEE_AGENDA_SLACK_USER_IDS: str = ""
    COMMITTEE_AGENDA_DATA_SOURCE_ID: str = ""
    COMMITTEE_AGENDA_DIR: str = "data/committee-agenda"

    # Exact, signed timesheet commands enqueue work without Linear credentials.
    TIMESHEET_COMMANDS_ENABLED: bool = False
    TIMESHEET_SLACK_TEAM_ID: str = ""
    TIMESHEET_SLACK_BOT_USER_ID: str = ""
    TIMESHEET_RECIPIENT_SLACK_ID: str = ""
    TIMESHEET_FIRST_CUTOFF: str = "2026-09-11"
    TIMESHEET_QUEUE_DIR: str = "/app/timesheets/queue"
    STUDIO_INVOICE_COMMANDS_ENABLED: bool = False
    STUDIO_INVOICE_QUEUE_DIR: str = "/app/timesheets/invoice-queue"

    # Client reporting queues contain request metadata only; source credentials
    # and owner/project mappings live in the separate Studio report worker.
    STUDIO_REPORTS_ENABLED: bool = False
    STUDIO_CLIENT_BALANCE_ENABLED: bool = False
    STUDIO_REPORTS_SLACK_TEAM_ID: str = ""
    STUDIO_REPORTS_QUEUE_DIR: str = "/app/studio-reports/queue"

    # Style only for general Community Roo replies. No additional events or tools.
    ROO_COMMUNITY_PERSONALITY_ENABLED: bool = False
    ROO_COMMUNITY_OPENAI_MODEL: str = ""
    ROO_COMMUNITY_PREFERENCES_FILE: str = ""
    # Public room observation, retention and speaking are separate capabilities.
    ROO_ROOM_TEAM_ID: str = ""
    ROO_ROOM_CHANNEL_IDS: str = ""
    ROO_ROOM_ALL_PUBLIC: bool = False
    ROO_ROOM_STATE_DIR: str = "data/community"
    ROO_ROOM_HISTORY_ENABLED: bool = False
    ROO_ROOM_RETENTION_DAYS: int = 30
    ROO_ROOM_REFERENCES_ENABLED: bool = False
    ROO_ROOM_CONTRIBUTIONS_ENABLED: bool = False
    ROO_ROOM_MODEL: str = ""
    ROO_MEME_MODE: Literal["off", "ratings", "rewards"] = "off"
    ROO_ROOM_MANAGERS: str = ""
    ROO_NATIVE_GRANTS: str = ""
    ROO_NATIVE_EVENT_KEY: Optional[str] = None
    PROACTIVE_TASKS_ENABLED: bool = False
    PROACTIVE_EVENT_BACKEND_ORIGIN: str = ""
    PROACTIVE_TASK_API_KEY: Optional[str] = None
    PROACTIVE_EVENT_TEAM_ID: str = ""
    PROACTIVE_EVENT_CHANNEL_IDS: str = ""
    PROACTIVE_TASK_BOT_USER_ID: str = ""

    # Context-aware channel replies. Disabled by default and restricted to an
    # explicit channel allowlist before any untagged message can be considered.
    ROO_CONTEXTUAL_RESPONSES_ENABLED: bool = False
    ROO_CONTEXTUAL_SHADOW_MODE: bool = False
    ROO_CONTEXTUAL_CHANNEL_IDS: str = ""
    ROO_CONTEXTUAL_MIN_CONFIDENCE: float = 0.90
    ROO_CONTEXTUAL_ADJACENCY_SECONDS: int = 3 * 60
    ROO_CONTEXTUAL_THREAD_TTL_SECONDS: int = 30 * 60
    ROO_CONTEXTUAL_MESSAGE_RECEIPT_TTL_SECONDS: int = 10 * 60
    ROO_CONTEXTUAL_CLASSIFIER_TIMEOUT_SECONDS: float = 5.0
    ROO_CONTEXTUAL_MODEL: Optional[str] = None
    ROO_IMPLICIT_ACTION_ALLOWLIST: str = (
        "respond_in_chat,mlai-points:balance,mlai-points:topup_points,"
        "mlai-points:link_founder_account"
    )
    
    # LLM Providers (at least one required)
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_VISION_MODEL: str = "gpt-6.1-terra"
    GOOGLE_API_KEY: Optional[str] = None
    ANTHROPIC_API_KEY: Optional[str] = None
    
    # External Services
    MLAI_BACKEND_URL: Optional[str] = None
    MLAI_API_KEY: Optional[str] = None
    ROO_API_KEY: Optional[str] = None
    INTERNAL_API_KEY: Optional[str] = None
    INTERNAL_MENTION_API_KEY: Optional[str] = None
    ROO_PRIVATE_COMMAND_API_KEY: Optional[str] = None
    RECONCILIATION_DOMAIN: str = "mlai.au"
    RECONCILIATION_AGENT_URL: Optional[str] = None
    RECONCILIATION_AGENT_TIMEOUT_SECONDS: float = 30.0
    LINEAR_DEFAULT_TEAM: Optional[str] = None
    LINEAR_CHANNEL_ISSUE_WRITES_ENABLED: bool = False

    # Additional report-only access in one exact public Roo Slack context.
    COWORKING_REPORT_SLACK_TEAM_ID: str = ""
    COWORKING_REPORT_SLACK_CHANNEL_ID: str = ""

    # Public/Admin trust boundary. Admin starts with no skills and no private
    # memory access until an explicit allowlist and scoped credential exist.
    ROO_SURFACE: Literal["public", "admin"] = "public"
    ROO_ENABLED_SKILLS: str = ""
    ROO_ALLOWED_CHANNEL_IDS: str = ""
    ROO_ALLOWED_DM_USER_IDS: str = ""
    # Public read-only evidence service. Never an Admin brain credential.
    COMPANY_CONTEXT_URL: str = ""
    COMPANY_CONTEXT_READ_API_KEY: str = ""
    COMPANY_CONTEXT_TIMEOUT_SECONDS: float = Field(default=15.0, ge=1, le=60)
    ORG_BRAIN_ENABLED: bool = False
    ORG_BRAIN_ACTIONS_ENABLED: bool = False
    ORG_BRAIN_API_KEY: Optional[str] = None
    ORG_BRAIN_BACKEND_TIMEOUT_SECONDS: float = 20.0
    ORG_BRAIN_MAX_CONTEXT_TOKENS: int = 6000
    ROO_UNIFIED_ADMIN_ROUTING_ENABLED: bool = False
    ORG_BRAIN_ROUTER_API_KEY: Optional[str] = None
    ROO_ADMIN_INTERNAL_URL: Optional[str] = None
    ROO_ADMIN_DISPATCH_SECRET: Optional[str] = None
    ROO_ADMIN_INTERNAL_ONLY: bool = False
    ROO_ADMIN_DISPATCH_MAX_AGE_SECONDS: int = 60
    ROO_ADMIN_DISPATCH_RECEIPT_TTL_SECONDS: int = 10 * 60
    ROO_ADMIN_DISPATCH_RECEIPTS_DB_PATH: str = "data/admin_dispatch_receipts.db"

    # GitHub OAuth
    GITHUB_CLIENT_ID: Optional[str] = None
    GITHUB_CLIENT_SECRET: Optional[str] = None
    SLACK_APP_URL: Optional[str] = None  # e.g. https://api.yourbot.com
    
    # Application
    # Explicit deployment environment. Security-sensitive routes fail closed
    # only when this is "production"; local development remains frictionless.
    ROO_ENVIRONMENT: str = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    SKILLS_DIR: str = "skills"
    TIMEZONE: str = "Australia/Melbourne"
    # Used by router v2 and contextual addressing. Override via ROUTER_MODEL
    # in .env; re-run `scripts/run_routing_eval.py --mode v2` after any change.
    ROUTER_MODEL: str = "gpt-6.2-sol"
    # Tool-calling client for the router and contextual addressing. Independent
    # of which other keys exist, so adding GOOGLE_API_KEY cannot reroute it.
    ROUTER_PROVIDER: str = "openai"
    ROUTER_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0, allow_inf_nan=False)
    ROUTER_MAX_RETRIES: int = Field(default=0, ge=0, le=2)
    # Optional explicit responder (default client) provider/model; unset keeps
    # the key-precedence default.
    LLM_PROVIDER: Optional[str] = None
    LLM_MODEL: Optional[str] = None
    LLM_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    LLM_MAX_RETRIES: int = Field(default=1, ge=0, le=2)
    LINEAR_MEETING_AUTO_CREATE_MIN_CONFIDENCE: float = 0.85
    LINEAR_MEETING_UNCERTAIN_MIN_CONFIDENCE: float = 0.65
    LINEAR_MEETING_EXTRACTION_CONCURRENCY: int = 3
    LINEAR_MEETING_EXTRACTION_TOTAL_TIMEOUT_SECONDS: float = 360.0
    LINEAR_MEETING_EXTRACTION_CHUNK_MAX_CHARS: int = 8000
    LINEAR_MEETING_EXTRACTION_RECOVERY_MAX_CHARS: int = 4000
    LINEAR_MEETING_EXTRACTION_RECOVERY_DEPTH: int = 2
    LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS: str = ""
    LINEAR_MEETING_CONTEXT_PROJECTS: str = ""
    LINEAR_PROJECT_SOURCES_JSON: str = "[]"
    LINEAR_PROJECT_NOTION_READ_TOKEN: Optional[str] = None
    LINEAR_TASK_SIZING_MODE: Optional[str] = None
    LINEAR_TASK_SIZING_AUTO_CREATE_MIN_CONFIDENCE: Optional[float] = None
    LINEAR_TASK_SIZING_CONTEXT_MAX_CHARS: Optional[int] = None
    LINEAR_TASK_SIZING_BATCH_SIZE: Optional[int] = None
    LINEAR_TASK_SIZING_RUBRIC_VERSION: Optional[str] = None
    LINEAR_PROJECT_SIZING_MAX_ISSUES: int = 500
    LINEAR_PROJECT_SIZING_INFERENCE_CONCURRENCY: int = 3
    # Deprecated fallbacks retained for existing deployments.
    LINEAR_STUDIO_SIZING_MODE: str = "required"
    LINEAR_STUDIO_SIZING_AUTO_CREATE_MIN_CONFIDENCE: float = 0.75
    LINEAR_STUDIO_SIZING_CONTEXT_MAX_CHARS: int = 40000
    LINEAR_STUDIO_SIZING_BATCH_SIZE: int = 3
    LINEAR_STUDIO_SIZING_RUBRIC_VERSION: str = "studio-effort-v1"
    LINEAR_CONTEXT_MAX_MESSAGES: int = 50
    LINEAR_CONTEXT_LOOKBACK_HOURS: int = 24
    LINEAR_CONTEXT_MAX_CHARS: int = 16000
    LINEAR_CONTEXTUAL_AUTO_CREATE_ENABLED: bool = True
    COWORKING_INTENTS_DB_PATH: str = "data/coworking_booking_intents.db"
    COWORKING_RETRY_POLL_SECONDS: float = 30.0
    COWORKING_INTENT_RETENTION_DAYS: int = 30
    FOUNDER_ACCOUNT_LINK_ENABLED: bool = False
    ROO_POINTS_SLACK_APPROVAL_RECOVERY_ENABLED: bool = True
    ROO_POINTS_TOPUP_ENABLED: bool = False
    ROO_EVENT_DISCOUNTS_ENABLED: bool = False
    ROO_EVENT_DISCOUNTS_SLACK_TEAM_ID: str = ""
    ROO_POINTS_TOPUP_BUTTONS_ENABLED: bool = False
    ROO_POINTS_STRIPE_CHECKOUT_HOSTS: str = "checkout.stripe.com"
    MEETING_ROOM_BOOKING_ENABLED: bool = False
    FOUNDER_TOOLS_LINK_ORIGINS: str = ""
    # Reply once when a verified MLAI Chat sender cannot use Roo yet (no Slack
    # link, or AI sharing off) instead of ignoring the message.
    BRIDGE_REFUSAL_REPLIES_ENABLED: bool = True
    EVENT_PHOTO_SLACK_TEAM_ID: str = ""
    EVENT_PHOTO_SLACK_CHANNEL_ID: str = ""
    EVENT_PHOTO_NATIVE_ROUTE_ENABLED: bool = False
    LUMA_LEGACY_SYNC_ENABLED: bool = True
    EVENT_PHOTO_DATA_DIR: str = "data/event_photo_rewards"

    BOOST_LINK_LOVE_ENABLED: bool = True
    BOOST_LINK_LOVE_CHANNEL_NAME: str = "boost-my-startup"
    BOOST_LINK_LOVE_CHANNEL_ID: str = ""
    BOOST_LINK_LOVE_DB_PATH: str = "data/link_love_awards.db"
    BOOST_LINK_LOVE_NOTIFICATION_DELAY_SECONDS: int = 60
    BOOST_LINK_LOVE_RETRY_POLL_SECONDS: float = 15.0
    BOOST_LINK_LOVE_MAX_RETRY_ATTEMPTS: int = 5
    BOOST_LINK_LOVE_MAX_ROOT_AGE_DAYS: int = 7
    BOOST_POST_ENFORCEMENT_REQUIRED: bool = False
    BOOST_POST_MODERATION_ENABLED: bool = False
    BOOST_POST_AUTO_DELETE_ENABLED: bool = False
    BOOST_POST_ENFORCEMENT_CUTOFF_TS: str = ""
    BOOST_POST_DECISION_TIMEOUT_SECONDS: float = 30.0
    BOOST_POST_RETRY_POLL_SECONDS: float = 15.0
    BOOST_POST_MAX_RETRY_ATTEMPTS: int = 5
    # Badge proposals (badge build R1 and R2). Both stay off until the
    # backend decision and nomination endpoints are deployed.
    BADGE_SLACK_ACTIONS_ENABLED: bool = False
    BADGE_ACTION_SIGNING_SECRET: str = ""
    BADGE_NOMINATIONS_ENABLED: bool = False
    START_HERE_INTRO_ENABLED: bool = True
    START_HERE_INTRO_CHANNEL_NAME: str = "_start-here"
    START_HERE_INTRO_DB_PATH: str = "data/start_here_introductions.db"
    START_HERE_INTRO_MIN_CONFIDENCE: float = 0.8
    START_HERE_INTRO_RETRY_POLL_SECONDS: float = 15.0
    START_HERE_INTRO_MAX_RETRY_ATTEMPTS: int = 5
    JOBS_SCHEDULER_ENABLED: bool = False
    JOBS_API_URL: Optional[str] = None
    JOBS_TRIGGER_TOKEN: Optional[str] = None
    JOBS_SCHEDULE_HOUR: int = 7
    JOBS_SCHEDULE_MINUTE: int = 0
    JOBS_COLLECT_LIVE: bool = True
    JOBS_POST_TO_SLACK: bool = False
    JOBS_SLACK_CHANNEL: Optional[str] = None
    JOBS_POST_TO_NOTION: bool = True
    JOBS_MAX_PAGES: Optional[int] = 1
    JOBS_PER_KEYWORD_LIMIT: Optional[int] = 5
    JOBS_RETRY_ATTEMPTS: int = 3
    JOBS_RETRY_DELAY_SECONDS: int = 300
    JOBS_FAILURE_STOP_AFTER_DAYS: int = 3

    # Simulated patient endpoint (health-hack 3D ward "Guess the Diagnosis").
    # Bearer auth may be omitted only in local development. Production startup
    # validation below requires a strong key and a separate safety-id salt.
    SIM_PATIENT_API_KEY: Optional[str] = None
    SIM_PATIENT_SAFETY_SALT: Optional[str] = None
    SIM_PATIENT_MODEL: str = "gpt-6.1-terra"
    SIM_PATIENT_REASONING_EFFORT: str = "low"
    # Must remain below MLAI Backend's 24s read timeout so abandoned model
    # calls do not outlive their authenticated gateway request.
    SIM_PATIENT_OPENAI_TIMEOUT_SECONDS: float = 20.0
    # The ward contest's active case (cases.yaml id). Pinned server-side so web
    # clients can never pick a case and farm tickets from cases not in play.
    SIM_ACTIVE_CASE_ID: int = 1
    # Contest cases the authenticated gateway may target (comma-separated
    # cases.yaml ids). Two wards run concurrently, so the gateway forwards the
    # player's chosen case; anything outside this set is refused so hidden or
    # retired cases can never leak dialogue or verdicts. Mirrors MLAI
    # Backend's HEALTH_HACK_OPEN_CASE_IDS default.
    SIM_OPEN_CASE_IDS: str = "1,2"

    @staticmethod
    def _split_configured_values(raw: str) -> frozenset[str]:
        return frozenset(
            value.strip()
            for value in str(raw or "").replace(",", " ").split()
            if value.strip()
        )

    @property
    def has_explicit_skill_allowlist(self) -> bool:
        return self.ROO_ENABLED_SKILLS.strip() == "[]" or bool(
            self._split_configured_values(self.ROO_ENABLED_SKILLS)
        )

    @property
    def enabled_skill_names(self) -> frozenset[str]:
        if self.ROO_ENABLED_SKILLS.strip() == "[]":
            return frozenset()
        configured = self._split_configured_values(self.ROO_ENABLED_SKILLS)
        if configured:
            return configured
        if self.ROO_SURFACE == "public":
            enabled = set(self.PUBLIC_DEFAULT_SKILLS)
            if self.MEETING_ROOM_BOOKING_ENABLED:
                enabled.add("meeting-room-booking")
            if self.STUDIO_REPORTS_ENABLED:
                enabled.add("studio-hours")
            if self.STUDIO_INVOICE_COMMANDS_ENABLED:
                enabled.add("studio-invoices")
            if self.STUDIO_CLIENT_BALANCE_ENABLED:
                enabled.add("studio-client-balance")
            return frozenset(enabled)
        return frozenset()

    @property
    def allowed_channel_ids(self) -> frozenset[str]:
        return self._split_configured_values(self.ROO_ALLOWED_CHANNEL_IDS)

    @property
    def allowed_dm_user_ids(self) -> frozenset[str]:
        return self._split_configured_values(self.ROO_ALLOWED_DM_USER_IDS)

    @property
    def contextual_channel_ids(self) -> frozenset[str]:
        return self._split_configured_values(self.ROO_CONTEXTUAL_CHANNEL_IDS)

    @property
    def committee_agenda_users(self) -> frozenset[str]:
        return self._split_configured_values(self.COMMITTEE_AGENDA_SLACK_USER_IDS)

    @property
    def implicit_action_allowlist(self) -> frozenset[str]:
        allowed = set(self._split_configured_values(self.ROO_IMPLICIT_ACTION_ALLOWLIST))
        if not self.FOUNDER_ACCOUNT_LINK_ENABLED:
            allowed.discard("mlai-points:link_founder_account")
        return frozenset(allowed)

    @property
    def roo_points_stripe_checkout_hosts(self) -> frozenset[str]:
        return frozenset(
            value.lower()
            for value in self._split_configured_values(
                self.ROO_POINTS_STRIPE_CHECKOUT_HOSTS
            )
        )

    @property
    def founder_tools_link_origins(self) -> frozenset[str]:
        return self._split_configured_values(self.FOUNDER_TOOLS_LINK_ORIGINS)


    def is_slack_context_allowed(
        self,
        *,
        channel_id: Optional[str],
        user_id: Optional[str],
        channel_type: Optional[str] = None,
    ) -> bool:
        if self.ROO_SURFACE == "public":
            return True
        if channel_type == "im":
            return bool(user_id and user_id in self.allowed_dm_user_ids)
        return bool(channel_id and channel_id in self.allowed_channel_ids)

    @property
    def authenticated_backend_required(self) -> bool:
        """Whether Public Roo requires a strict backend credential and origin."""
        return bool(
            self.ROO_SURFACE == "public"
            and (
                self.is_production
                or self.MEETING_ROOM_BOOKING_ENABLED
            )
        )

    @model_validator(mode="after")
    def validate_committee_agenda(self):
        if not self.COMMITTEE_AGENDA_ENABLED:
            return self
        if (self.ROO_SURFACE != "public"
                or not re.fullmatch(r"T[A-Z0-9]+", self.COMMITTEE_AGENDA_SLACK_TEAM_ID)
                or not re.fullmatch(r"C[A-Z0-9]+", self.COMMITTEE_AGENDA_SLACK_CHANNEL_ID)
                or not self.committee_agenda_users
                or any(not re.fullmatch(r"[UW][A-Z0-9]+", user) for user in self.committee_agenda_users)
                or not self.COMMITTEE_AGENDA_DIR.strip()):
            raise ValueError("Committee agenda requires Public Roo, one team and channel, users and private storage")
        try:
            UUID(self.COMMITTEE_AGENDA_DATA_SOURCE_ID)
            ZoneInfo(self.TIMEZONE)
        except (ValueError, KeyError):
            raise ValueError("Committee agenda requires a Notion data source UUID and valid timezone") from None
        return self

    @model_validator(mode="after")
    def validate_contextual_responses(self):
        if self.COMPANY_CONTEXT_URL and backend_authority(self.COMPANY_CONTEXT_URL) is None:
            raise ValueError("COMPANY_CONTEXT_URL must be an HTTP(S) root URL without credentials")
        internal_admin = bool(
            self.ROO_SURFACE == "admin" and self.ROO_ADMIN_INTERNAL_ONLY
        )
        if not internal_admin and (
            not str(self.SLACK_BOT_TOKEN or "").strip()
            or not str(self.SLACK_SIGNING_SECRET or "").strip()
        ):
            raise ValueError("Slack bot token and signing secret are required")
        if not 1 <= self.SLACK_REQUEST_MAX_AGE_SECONDS <= 300:
            raise ValueError("SLACK_REQUEST_MAX_AGE_SECONDS must be between 1 and 300")
        if self.SLACK_RECEIPT_TTL_SECONDS < self.SLACK_REQUEST_MAX_AGE_SECONDS:
            raise ValueError(
                "SLACK_RECEIPT_TTL_SECONDS must be at least SLACK_REQUEST_MAX_AGE_SECONDS"
            )
        if not 5 <= self.SLACK_EVENT_PROCESSING_LEASE_SECONDS < self.SLACK_RECEIPT_TTL_SECONDS:
            raise ValueError(
                "SLACK_EVENT_PROCESSING_LEASE_SECONDS must be at least 5 seconds "
                "and shorter than SLACK_RECEIPT_TTL_SECONDS"
            )
        if not str(self.SLACK_RECEIPTS_DB_PATH or "").strip():
            raise ValueError("SLACK_RECEIPTS_DB_PATH is required")
        if not str(self.SLACK_CONTEXTUAL_STATE_DB_PATH or "").strip():
            raise ValueError("SLACK_CONTEXTUAL_STATE_DB_PATH is required")
        rooms = self._split_configured_values(self.ROO_ROOM_CHANNEL_IDS)
        if not 1 <= self.ROO_ROOM_RETENTION_DAYS <= 90 or not self.ROO_ROOM_STATE_DIR.strip():
            raise ValueError("Supply a private room state directory and 1 to 90 retention days")
        if rooms or self.ROO_ROOM_ALL_PUBLIC:
            if not re.fullmatch(r"T[A-Z0-9]+", self.ROO_ROOM_TEAM_ID) or any(
                not re.fullmatch(r"C[A-Z0-9]+", channel) for channel in rooms
            ):
                raise ValueError("Room observation requires a workspace and public channel IDs")
        if self.ROO_SURFACE != "public" and any((
                rooms, self.ROO_ROOM_ALL_PUBLIC, self.ROO_ROOM_HISTORY_ENABLED,
                self.ROO_ROOM_REFERENCES_ENABLED, self.ROO_ROOM_CONTRIBUTIONS_ENABLED,
                self.ROO_MEME_MODE != "off",
                self.ROO_NATIVE_GRANTS, self.ROO_NATIVE_EVENT_KEY, self.PROACTIVE_TASKS_ENABLED,
                self.PROACTIVE_TASK_API_KEY)):
            raise ValueError("Community conversation and task capabilities belong to Public Roo")
        reserved_keys = (self.ROO_API_KEY, self.INTERNAL_MENTION_API_KEY, self.ROO_PRIVATE_COMMAND_API_KEY,
                         self.SLACK_SIGNING_SECRET, self.SLACK_BOT_TOKEN)
        if self.ROO_NATIVE_GRANTS or self.ROO_NATIVE_EVENT_KEY:
            if (not self.ROO_NATIVE_EVENT_KEY or not re.fullmatch(r"[!-~]{32,512}", self.ROO_NATIVE_EVENT_KEY)
                    or self.ROO_NATIVE_EVENT_KEY in reserved_keys or not self.ROO_API_KEY or not self.MLAI_BACKEND_URL):
                raise ValueError("Native rooms require a separate event key and backend credentials")
            from .community.native import NativeGrant, NativeService, NativeUnavailable
            import json
            try:
                NativeService(base_url=self.MLAI_BACKEND_URL, credential=self.ROO_API_KEY)
                grants = [NativeGrant(**data) for data in json.loads(self.ROO_NATIVE_GRANTS)]
                if (not grants or len({grant.room for grant in grants}) != len(grants)
                        or len({(g.installation_id, g.channel_id) for g in grants}) != len(grants)):
                    raise ValueError()
            except (TypeError, ValueError, NativeUnavailable, RecursionError):
                raise ValueError("Supply distinct public Chat rooms with valid grants and an HTTPS backend") from None
        if self.PROACTIVE_TASKS_ENABLED:
            from .proactive.config import root_url
            if (not self.PROACTIVE_TASK_API_KEY or not re.fullmatch(r"[!-~]{32,512}", self.PROACTIVE_TASK_API_KEY)
                    or self.PROACTIVE_TASK_API_KEY in (*reserved_keys, self.ROO_NATIVE_EVENT_KEY)
                    or any(not re.fullmatch(r"C[A-Z0-9]+", c.strip()) for c in self.PROACTIVE_EVENT_CHANNEL_IDS.split(","))
                    or not re.fullmatch(r"[UW][A-Z0-9]+", self.PROACTIVE_TASK_BOT_USER_ID)
                    or not re.fullmatch(r"T[A-Z0-9]+", self.PROACTIVE_EVENT_TEAM_ID)):
                raise ValueError("Hermes admission needs its own credential, origin, team, bot and channels")
            root_url(self.PROACTIVE_EVENT_BACKEND_ORIGIN)
        if not 1 <= self.COWORKING_INTENT_RETENTION_DAYS <= 365:
            raise ValueError(
                "COWORKING_INTENT_RETENTION_DAYS must be between 1 and 365"
            )
        if not 0.5 <= self.ROO_CONTEXTUAL_MIN_CONFIDENCE <= 1.0:
            raise ValueError("ROO_CONTEXTUAL_MIN_CONFIDENCE must be between 0.5 and 1.0")
        if self.ROO_CONTEXTUAL_ADJACENCY_SECONDS <= 0:
            raise ValueError("ROO_CONTEXTUAL_ADJACENCY_SECONDS must be positive")
        if self.ROO_CONTEXTUAL_THREAD_TTL_SECONDS <= 0:
            raise ValueError("ROO_CONTEXTUAL_THREAD_TTL_SECONDS must be positive")
        if self.ROO_CONTEXTUAL_MESSAGE_RECEIPT_TTL_SECONDS <= 0:
            raise ValueError("ROO_CONTEXTUAL_MESSAGE_RECEIPT_TTL_SECONDS must be positive")
        if not 0 < self.ROO_CONTEXTUAL_CLASSIFIER_TIMEOUT_SECONDS <= 30:
            raise ValueError(
                "ROO_CONTEXTUAL_CLASSIFIER_TIMEOUT_SECONDS must be between 0 and 30"
            )
        if any(
            not re.fullmatch(r"[CG][A-Z0-9]+", channel_id)
            for channel_id in self.contextual_channel_ids
        ):
            raise ValueError("ROO_CONTEXTUAL_CHANNEL_IDS contains invalid channel IDs")
        if self.ROO_CONTEXTUAL_RESPONSES_ENABLED and not self.contextual_channel_ids:
            raise ValueError(
                "Contextual Roo responses require ROO_CONTEXTUAL_CHANNEL_IDS"
            )
        if self.ROO_SURFACE == "admin" and self.ROO_CONTEXTUAL_RESPONSES_ENABLED:
            raise ValueError("Admin Roo cannot enable contextual channel responses")
        if self.ROO_SURFACE == "admin" and self.ROO_CONTEXTUAL_SHADOW_MODE:
            raise ValueError("Admin Roo cannot enable contextual shadow mode")
        if (
            self.ROO_POINTS_TOPUP_BUTTONS_ENABLED
            and not self.roo_points_stripe_checkout_hosts
        ):
            raise ValueError(
                "ROO_POINTS_STRIPE_CHECKOUT_HOSTS is required when top-up buttons are enabled"
            )
        if (
            self.ROO_SURFACE == "public"
            and self.is_production
            and self.FOUNDER_ACCOUNT_LINK_ENABLED
            and not self.founder_tools_link_origins
        ):
            raise ValueError(
                "FOUNDER_TOOLS_LINK_ORIGINS must contain an allowed origin in production"
            )
        for configured_origin in self.founder_tools_link_origins:
            try:
                parsed_origin = urlparse(configured_origin)
                origin_port = parsed_origin.port
            except ValueError as exc:
                raise ValueError(
                    "FOUNDER_TOOLS_LINK_ORIGINS contains an invalid origin"
                ) from exc
            hostname = str(parsed_origin.hostname or "")
            normalized_hostname = hostname.lower()
            is_localhost = normalized_hostname in {"localhost", "127.0.0.1", "::1"}
            if (
                not hostname
                or hostname.endswith(".")
                or parsed_origin.username
                or parsed_origin.password
                or parsed_origin.query
                or parsed_origin.fragment
                or parsed_origin.path not in {"", "/"}
                or origin_port is None and parsed_origin.netloc.endswith(":")
            ):
                raise ValueError(
                    "FOUNDER_TOOLS_LINK_ORIGINS contains an invalid origin"
                )
            try:
                hostname.encode("ascii")
            except UnicodeEncodeError as exc:
                raise ValueError(
                    "FOUNDER_TOOLS_LINK_ORIGINS must use ASCII hostnames"
                ) from exc
            if is_localhost:
                if self.is_production or parsed_origin.scheme != "http":
                    raise ValueError(
                        "Founder Tools localhost origins are allowed only over HTTP outside production"
                    )
            elif parsed_origin.scheme != "https" or origin_port not in {None, 443}:
                raise ValueError(
                    "Founder Tools origins must use HTTPS on the default port"
                )
        if self.LINEAR_CHANNEL_ISSUE_WRITES_ENABLED:
            if self.ROO_SURFACE != "public":
                raise ValueError("Linear channel issue writes are available only on Public Roo")
            if not str(self.MLAI_BACKEND_URL or "").strip():
                raise ValueError(
                    "MLAI_BACKEND_URL is required when Linear channel issue writes are enabled"
                )
            if not str(self.ROO_API_KEY or "").strip():
                raise ValueError(
                    "ROO_API_KEY is required when Linear channel issue writes are enabled"
                )

        boost_channel_id = str(self.BOOST_LINK_LOVE_CHANNEL_ID or "").strip()
        if self.EVENT_PHOTO_SLACK_TEAM_ID or self.EVENT_PHOTO_SLACK_CHANNEL_ID:
            if self.ROO_SURFACE != "public":
                raise ValueError("Event photo rewards require Public Roo")
            if not re.fullmatch(r"T[A-Z0-9]+", self.EVENT_PHOTO_SLACK_TEAM_ID):
                raise ValueError("EVENT_PHOTO_SLACK_TEAM_ID must be a Slack workspace ID")
            if not re.fullmatch(r"C[A-Z0-9]+", self.EVENT_PHOTO_SLACK_CHANNEL_ID):
                raise ValueError("EVENT_PHOTO_SLACK_CHANNEL_ID must be a public Slack channel ID")
            if not self.EVENT_PHOTO_DATA_DIR.strip():
                raise ValueError("Event photo rewards require a persistent data directory")
            if not self.MLAI_BACKEND_URL or not self.ROO_API_KEY:
                raise ValueError("Event photo rewards require MLAI_BACKEND_URL and ROO_API_KEY")
        moderator_user_id = str(self.SLACK_MODERATOR_USER_ID or "").strip()
        moderator_team_id = str(self.SLACK_MODERATOR_TEAM_ID or "").strip()
        cutoff_ts = str(self.BOOST_POST_ENFORCEMENT_CUTOFF_TS or "").strip()
        if boost_channel_id and not re.fullmatch(r"C[A-Z0-9]+", boost_channel_id):
            raise ValueError("BOOST_LINK_LOVE_CHANNEL_ID must be a public Slack channel ID")
        if moderator_user_id and not re.fullmatch(r"[UW][A-Z0-9]+", moderator_user_id):
            raise ValueError("SLACK_MODERATOR_USER_ID is invalid")
        if moderator_team_id and not re.fullmatch(r"T[A-Z0-9]+", moderator_team_id):
            raise ValueError("SLACK_MODERATOR_TEAM_ID is invalid")
        if cutoff_ts and not re.fullmatch(r"\d{8,}\.\d+", cutoff_ts):
            raise ValueError("BOOST_POST_ENFORCEMENT_CUTOFF_TS must be a Slack timestamp")
        if not 1 <= self.BOOST_POST_DECISION_TIMEOUT_SECONDS <= 120:
            raise ValueError("BOOST_POST_DECISION_TIMEOUT_SECONDS must be between 1 and 120")
        if not 1 <= self.BOOST_POST_RETRY_POLL_SECONDS <= 300:
            raise ValueError("BOOST_POST_RETRY_POLL_SECONDS must be between 1 and 300")
        if not 1 <= self.BOOST_POST_MAX_RETRY_ATTEMPTS <= 20:
            raise ValueError("BOOST_POST_MAX_RETRY_ATTEMPTS must be between 1 and 20")
        if self.is_production and self.ROO_SURFACE == "public" and self.BOOST_POST_ENFORCEMENT_REQUIRED:
            if not (
                self.BOOST_POST_MODERATION_ENABLED
                and self.BOOST_POST_AUTO_DELETE_ENABLED
                and self.EVENT_PHOTO_NATIVE_ROUTE_ENABLED
                and boost_channel_id == self.EVENT_PHOTO_SLACK_CHANNEL_ID == "C09BQAWJ66R"
                and moderator_team_id == self.EVENT_PHOTO_SLACK_TEAM_ID == "T05N9C1QSJC"
            ):
                raise ValueError("Public Roo production requires enforced moderation for #boost-my-socials")
        if self.BOOST_POST_MODERATION_ENABLED:
            if self.ROO_SURFACE != "public":
                raise ValueError("Boost-post moderation is available only on Public Roo")
            if not self.BOOST_LINK_LOVE_ENABLED:
                raise ValueError("Boost-post moderation requires BOOST_LINK_LOVE_ENABLED")
            if not boost_channel_id:
                raise ValueError("Boost-post moderation requires BOOST_LINK_LOVE_CHANNEL_ID")
            if not cutoff_ts:
                raise ValueError(
                    "Boost-post moderation requires BOOST_POST_ENFORCEMENT_CUTOFF_TS"
                )
            if not self.MLAI_BACKEND_URL:
                raise ValueError("Boost-post moderation requires MLAI_BACKEND_URL")
        if self.BOOST_POST_AUTO_DELETE_ENABLED:
            if not self.BOOST_POST_MODERATION_ENABLED:
                raise ValueError("Boost-post auto-delete requires moderation to be enabled")
            if not self.SLACK_MODERATOR_USER_TOKEN:
                raise ValueError("Boost-post auto-delete requires SLACK_MODERATOR_USER_TOKEN")
            if not moderator_user_id or not moderator_team_id:
                raise ValueError(
                    "Boost-post auto-delete requires moderator user and team IDs"
                )
            token = str(self.SLACK_MODERATOR_USER_TOKEN)
            if not (token.startswith("xoxp-") or token.startswith("xoxe.xoxp-")):
                raise ValueError("SLACK_MODERATOR_USER_TOKEN must be a Slack user token")
        if self.BADGE_SLACK_ACTIONS_ENABLED:
            if self.ROO_SURFACE != "public":
                raise ValueError("Badge proposal buttons are available only on Public Roo")
            if len(str(self.BADGE_ACTION_SIGNING_SECRET or "").strip()) < 32:
                raise ValueError(
                    "Badge proposal buttons require BADGE_ACTION_SIGNING_SECRET "
                    "of at least 32 characters"
                )
            if not self.MLAI_BACKEND_URL or not self.ROO_API_KEY:
                raise ValueError("Badge proposal buttons require MLAI_BACKEND_URL and ROO_API_KEY")
        if self.BADGE_NOMINATIONS_ENABLED:
            if self.ROO_SURFACE != "public":
                raise ValueError("Badge nominations are available only on Public Roo")
            if not self.MLAI_BACKEND_URL or not self.ROO_API_KEY:
                raise ValueError("Badge nominations require MLAI_BACKEND_URL and ROO_API_KEY")
        if self.ROO_SURFACE == "admin" and self.SLACK_MODERATOR_USER_TOKEN:
            raise ValueError("Admin Roo cannot receive the Slack moderator user token")

        enabled_skills = self.enabled_skill_names
        invalid_skill_names = {
            name
            for name in enabled_skills
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
        }
        if invalid_skill_names:
            raise ValueError(
                "ROO_ENABLED_SKILLS contains invalid names: "
                + ", ".join(sorted(invalid_skill_names))
            )
        if (
            "meeting-room-booking" in enabled_skills
            and not self.MEETING_ROOM_BOOKING_ENABLED
        ):
            raise ValueError(
                "meeting-room-booking cannot be enabled unless "
                "MEETING_ROOM_BOOKING_ENABLED is true"
            )
        if (
            "studio-client-balance" in enabled_skills
            and not self.STUDIO_CLIENT_BALANCE_ENABLED
        ):
            raise ValueError(
                "studio-client-balance cannot be enabled unless "
                "STUDIO_CLIENT_BALANCE_ENABLED is true"
            )
        if self.STUDIO_CLIENT_BALANCE_ENABLED and self.ROO_SURFACE != "public":
            raise ValueError("Studio client balance reports are available only on Public Roo")
        if self.MEETING_ROOM_BOOKING_ENABLED:
            if self.ROO_SURFACE != "public":
                raise ValueError(
                    "Meeting-room booking is available only on Public Roo"
                )
            if not str(self.MLAI_BACKEND_URL or "").strip():
                raise ValueError(
                    "MLAI_BACKEND_URL is required when "
                    "MEETING_ROOM_BOOKING_ENABLED is true"
                )
            if not str(self.ROO_API_KEY or "").strip():
                raise ValueError(
                    "ROO_API_KEY is required when "
                    "MEETING_ROOM_BOOKING_ENABLED is true"
                )
        if self.authenticated_backend_required:
            if not str(self.MLAI_BACKEND_URL or "").strip():
                raise ValueError(
                    "MLAI_BACKEND_URL is required for Public Roo's authenticated "
                    "backend identity"
                )
            if not str(self.ROO_API_KEY or "").strip():
                raise ValueError(
                    "ROO_API_KEY is required for Public Roo's authenticated "
                    "backend identity"
                )
            mutation_backend_authority = backend_authority(
                str(self.MLAI_BACKEND_URL or "")
            )
            if mutation_backend_authority is None:
                raise ValueError(
                    "MLAI_BACKEND_URL must be a non-secret HTTP(S) root origin "
                    "without a path when Public Roo authenticates to the backend"
                )
            if (
                self.is_production
                and mutation_backend_authority
                not in PRODUCTION_MUTATION_BACKEND_AUTHORITIES
            ):
                raise ValueError(
                    "MLAI_BACKEND_URL must target the reviewed MLAI production "
                    "backend authority when Public Roo authenticates to the backend"
                )
        if self.ROO_SURFACE == "public":
            if (
                self.ORG_BRAIN_ENABLED
                or self.ORG_BRAIN_ACTIONS_ENABLED
                or self.ORG_BRAIN_API_KEY
            ):
                raise ValueError(
                    "Public Roo cannot receive organisational-brain access"
                )
            private_skills = enabled_skills & self.PRIVATE_SKILLS
            if private_skills:
                raise ValueError(
                    "Public Roo cannot enable private skills: "
                    + ", ".join(sorted(private_skills))
                )
            unified_values_present = bool(
                self.ORG_BRAIN_ROUTER_API_KEY
                or self.ROO_ADMIN_INTERNAL_URL
                or self.ROO_ADMIN_DISPATCH_SECRET
            )
            if self.ROO_UNIFIED_ADMIN_ROUTING_ENABLED:
                if not str(self.MLAI_BACKEND_URL or "").strip():
                    raise ValueError(
                        "Unified Admin routing requires MLAI_BACKEND_URL"
                    )
                if not re.fullmatch(
                    r"mlai_sp_[0-9a-f]{32}\.[A-Za-z0-9_-]{32,128}",
                    str(self.ORG_BRAIN_ROUTER_API_KEY or ""),
                ):
                    raise ValueError(
                        "Unified Admin routing requires a scoped router service principal"
                    )
                parsed_admin_url = urlparse(
                    str(self.ROO_ADMIN_INTERNAL_URL or "").strip()
                )
                if (
                    parsed_admin_url.scheme not in {"http", "https"}
                    or not parsed_admin_url.hostname
                    or parsed_admin_url.username
                    or parsed_admin_url.password
                    or parsed_admin_url.query
                    or parsed_admin_url.fragment
                    or parsed_admin_url.path not in {"", "/"}
                ):
                    raise ValueError(
                        "Unified Admin routing requires a valid internal Admin URL"
                    )
                if self.is_production and (
                    parsed_admin_url.scheme != "http"
                    or parsed_admin_url.hostname != "roo-admin"
                    or parsed_admin_url.port != 8000
                ):
                    raise ValueError(
                        "Production Admin routing must use http://roo-admin:8000"
                    )
                if len(str(self.ROO_ADMIN_DISPATCH_SECRET or "")) < 32:
                    raise ValueError(
                        "Unified Admin routing requires a 32-character dispatch secret"
                    )
                if hmac.compare_digest(
                    str(self.ROO_ADMIN_DISPATCH_SECRET),
                    str(self.SLACK_SIGNING_SECRET),
                ):
                    raise ValueError(
                        "Admin dispatch and Slack signing secrets must be distinct"
                    )
            elif unified_values_present:
                raise ValueError(
                    "Unified Admin routing credentials require ROO_UNIFIED_ADMIN_ROUTING_ENABLED"
                )
            return self

        if not 1 <= self.ORG_BRAIN_BACKEND_TIMEOUT_SECONDS <= 60:
            raise ValueError(
                "ORG_BRAIN_BACKEND_TIMEOUT_SECONDS must be between 1 and 60"
            )
        if not 1000 <= self.ORG_BRAIN_MAX_CONTEXT_TOKENS <= 12000:
            raise ValueError(
                "ORG_BRAIN_MAX_CONTEXT_TOKENS must be between 1000 and 12000"
            )
        if (
            not internal_admin
            and not self.allowed_channel_ids
            and not self.allowed_dm_user_ids
        ):
            raise ValueError(
                "Admin Roo requires ROO_ALLOWED_CHANNEL_IDS or ROO_ALLOWED_DM_USER_IDS"
            )
        if any(
            not re.fullmatch(r"G[A-Z0-9]+", value)
            for value in self.allowed_channel_ids
        ):
            raise ValueError(
                "Admin Roo allowlists contain invalid public or direct-message "
                "channel IDs; channels must use private G-prefixed Slack IDs"
            )
        if any(
            not re.fullmatch(r"[UW][A-Z0-9]+", value)
            for value in self.allowed_dm_user_ids
        ):
            raise ValueError("Admin Roo contains an invalid Slack user ID")
        if self.ORG_BRAIN_ENABLED:
            if not self.ORG_BRAIN_API_KEY:
                raise ValueError(
                    "Admin Roo brain access requires ORG_BRAIN_API_KEY"
                )
            if not re.fullmatch(
                r"mlai_sp_[0-9a-f]{32}\.[A-Za-z0-9_-]{32,128}",
                self.ORG_BRAIN_API_KEY,
            ):
                raise ValueError(
                    "ORG_BRAIN_API_KEY must be a scoped service-principal credential"
                )
            if "admin-brain" not in enabled_skills:
                raise ValueError(
                    "ORG_BRAIN_ENABLED requires admin-brain in ROO_ENABLED_SKILLS"
                )
        elif self.ORG_BRAIN_API_KEY:
            raise ValueError(
                "ORG_BRAIN_API_KEY cannot be present while ORG_BRAIN_ENABLED is false"
            )
        if self.ORG_BRAIN_ACTIONS_ENABLED:
            if not self.ORG_BRAIN_ENABLED:
                raise ValueError(
                    "Admin Roo controlled actions require ORG_BRAIN_ENABLED"
                )
            if "admin-actions" not in enabled_skills:
                raise ValueError(
                    "ORG_BRAIN_ACTIONS_ENABLED requires admin-actions in ROO_ENABLED_SKILLS"
                )
        elif "admin-actions" in enabled_skills:
            raise ValueError(
                "admin-actions cannot be enabled while ORG_BRAIN_ACTIONS_ENABLED is false"
            )
        if internal_admin:
            if self.SLACK_BOT_TOKEN or self.SLACK_SIGNING_SECRET:
                raise ValueError(
                    "Internal Admin Roo must not receive Slack application credentials"
                )
            if self.OPENAI_API_KEY or self.GOOGLE_API_KEY or self.ANTHROPIC_API_KEY:
                raise ValueError(
                    "Internal Admin Roo must not receive an LLM provider credential"
                )
            if (
                self.ROO_UNIFIED_ADMIN_ROUTING_ENABLED
                or self.ORG_BRAIN_ROUTER_API_KEY
                or self.ROO_ADMIN_INTERNAL_URL
            ):
                raise ValueError(
                    "Internal Admin Roo cannot act as the public routing gateway"
                )
            if len(str(self.ROO_ADMIN_DISPATCH_SECRET or "")) < 32:
                raise ValueError(
                    "Internal Admin Roo requires a 32-character dispatch secret"
                )
            if not str(self.MLAI_BACKEND_URL or "").strip():
                raise ValueError("Internal Admin Roo requires MLAI_BACKEND_URL")
            if hmac.compare_digest(
                str(self.ROO_ADMIN_DISPATCH_SECRET),
                str(self.ORG_BRAIN_API_KEY),
            ):
                raise ValueError(
                    "Admin dispatch and memory credentials must be distinct"
                )
            if not str(self.ROO_ADMIN_DISPATCH_RECEIPTS_DB_PATH or "").strip():
                raise ValueError("Internal Admin Roo requires a dispatch receipt database")
            if not 1 <= self.ROO_ADMIN_DISPATCH_MAX_AGE_SECONDS <= 60:
                raise ValueError(
                    "ROO_ADMIN_DISPATCH_MAX_AGE_SECONDS must be between 1 and 60"
                )
            if (
                self.ROO_ADMIN_DISPATCH_RECEIPT_TTL_SECONDS
                < self.ROO_ADMIN_DISPATCH_MAX_AGE_SECONDS
            ):
                raise ValueError(
                    "ROO_ADMIN_DISPATCH_RECEIPT_TTL_SECONDS must cover the replay window"
                )
        return self

    @property
    def sim_open_case_ids(self) -> frozenset[int]:
        """Open contest cases. Malformed tokens are skipped and the active
        case is always included, so a bad env value narrows the set at worst —
        it can never brick the default (active-case) path."""
        ids = {self.SIM_ACTIVE_CASE_ID}
        for token in self.SIM_OPEN_CASE_IDS.split(","):
            token = token.strip()
            if not token:
                continue
            try:
                ids.add(int(token))
            except ValueError:
                continue
        return frozenset(ids)

    @property
    def is_production(self) -> bool:
        """Whether production-only fail-closed controls must be enforced."""
        return self.ROO_ENVIRONMENT.strip().lower() in {"production", "prod"}

    @property
    def default_llm_provider(self) -> str:
        """Explicit LLM_PROVIDER, else the first available key."""
        if self.LLM_PROVIDER:
            return self.LLM_PROVIDER.strip().lower()
        if self.GOOGLE_API_KEY:
            return "gemini"
        if self.OPENAI_API_KEY:
            return "openai"
        if self.ANTHROPIC_API_KEY:
            return "anthropic"
        raise ValueError("No LLM API key configured")


# Singleton settings instance
_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get or create the settings singleton."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


_PROVIDER_KEYS = {"openai": "OPENAI_API_KEY", "gemini": "GOOGLE_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
# Only OpenAIClient (OpenAI, and Gemini via its compatibility layer) implements chat_tools.
_TOOL_CALLING_PROVIDERS = {"openai", "gemini"}


def _model_matches(provider: str, model: str) -> bool:
    """Check model families and known incompatibilities without contacting providers."""
    slug = model.strip().lower()
    if slug.startswith("ft:"):
        fine_tune = slug.split(":", 2)
        if provider != "openai" or len(fine_tune) != 3 or not fine_tune[2]:
            return False
        slug = fine_tune[1]
    if provider == "gemini":
        return slug.startswith("gemini-") and not re.search(
            r"-(embedding|image|nano-banana|tts|live|native-audio|computer-use|decision)(-|$)", slug
        )
    if provider == "anthropic":
        return slug.startswith("claude-") and slug not in {
            "claude-3-5-sonnet-20240620",
            "claude-3-5-sonnet-20241022",
        }
    return (
        bool(re.match(r"^(gpt-[456]|o[134])(?:[.o-]|$)", slug))
        and slug not in {"o1-preview", "o1-mini"}
        and not re.search(r"-(audio|realtime|transcribe|tts|image|instruct|search-preview|pro)(-|$)", slug)
    )


def _supports_openai_image_input(model: str) -> bool:
    slug = model.strip().lower().removeprefix("ft:").partition(":")[0]
    return bool(re.match(
        r"^(?:gpt-(?:4o|4\.1|[56])(?:[.-]|$)|(?:o1|o3|o4-mini)(?:-\d{4}-\d{2}-\d{2})?$)",
        slug,
    ))


def contextual_llm_provider(settings: Settings, model: Optional[str] = None) -> str:
    """Keep explicit contextual model overrides on their compatible endpoint."""
    model = (model or settings.ROO_CONTEXTUAL_MODEL or "").strip()
    if model:
        for provider in ("openai", "gemini"):
            if _model_matches(provider, model):
                return provider
    return settings.ROUTER_PROVIDER.strip().lower()


def validate_llm_roles(settings: Settings) -> list[str]:
    """Check each inference role's provider/key/model pairing without network calls.

    Raises ValueError listing every incompatible pairing; returns non-fatal warnings.
    """
    errors: list[str] = []
    warnings: list[str] = []

    def has_key(provider: str) -> bool:
        return bool(getattr(settings, _PROVIDER_KEYS[provider], None))

    def check_model(role: str, setting: str, provider: str, model: Optional[str]) -> None:
        if model and not _model_matches(provider, model):
            errors.append(f"{role}: {setting}={model!r} is incompatible with the {provider} endpoint")

    router = (settings.ROUTER_PROVIDER or "").strip().lower()
    if not settings.ROUTER_MODEL.strip():
        errors.append("router: ROUTER_MODEL must not be blank")
    if router not in _TOOL_CALLING_PROVIDERS:
        errors.append(
            f"router: ROUTER_PROVIDER={router!r} must be one of "
            f"{sorted(_TOOL_CALLING_PROVIDERS)} (tool calling)"
        )
    else:
        if not has_key(router):
            errors.append(f"router: ROUTER_PROVIDER={router} needs {_PROVIDER_KEYS[router]}")
        check_model("router", "ROUTER_MODEL", router, settings.ROUTER_MODEL)
    contextual_model = (settings.ROO_CONTEXTUAL_MODEL or "").strip()
    if contextual_model:
        contextual_provider = contextual_llm_provider(settings)
        if contextual_provider in _TOOL_CALLING_PROVIDERS:
            check_model("contextual addressing", "ROO_CONTEXTUAL_MODEL", contextual_provider, contextual_model)
            if contextual_provider != router and not has_key(contextual_provider):
                errors.append(
                    f"contextual addressing: ROO_CONTEXTUAL_MODEL needs {_PROVIDER_KEYS[contextual_provider]}"
                )

    responder: Optional[str]
    if settings.LLM_PROVIDER:
        responder = settings.LLM_PROVIDER.strip().lower()
        if responder not in _PROVIDER_KEYS:
            errors.append(f"responder: LLM_PROVIDER={responder!r} must be one of {sorted(_PROVIDER_KEYS)}")
            responder = None
        elif not has_key(responder):
            errors.append(f"responder: LLM_PROVIDER={responder} needs {_PROVIDER_KEYS[responder]}")
    else:
        responder = next((p for p in ("gemini", "openai", "anthropic") if has_key(p)), None)
        if responder is None and settings.LLM_MODEL:
            errors.append("responder: LLM_MODEL is set but no LLM API key is configured")
    if responder:
        check_model("responder", "LLM_MODEL", responder, (settings.LLM_MODEL or "").strip())

    # Vision and specialists use the OpenAI endpoint.
    from .linear_inference import LINEAR_SKILL_MODEL

    vision_model = settings.OPENAI_VISION_MODEL.strip()
    if not vision_model:
        errors.append("vision: OPENAI_VISION_MODEL must not be blank")
    elif not _model_matches("openai", vision_model) or not _supports_openai_image_input(vision_model):
        errors.append(f"vision: OPENAI_VISION_MODEL={vision_model!r} must support image input on OpenAI")

    sim_patient_model = settings.SIM_PATIENT_MODEL.strip()
    if not sim_patient_model:
        errors.append("specialist: SIM_PATIENT_MODEL must not be blank")
    else:
        check_model("specialist", "SIM_PATIENT_MODEL", "openai", sim_patient_model)

    for setting, model in (
        ("ROO_POINTS_CLAIM_MODEL", (settings.ROO_POINTS_CLAIM_MODEL or "").strip()),
        ("LINEAR_SKILL_MODEL", LINEAR_SKILL_MODEL),
    ):
        check_model("specialist", setting, "openai", model)
    if not settings.OPENAI_API_KEY:
        warnings.append(
            "OPENAI_API_KEY missing: vision, sim patient, ward, Linear and hackathon specialists are unavailable"
        )

    if errors:
        raise ValueError("Incompatible LLM configuration: " + "; ".join(errors))
    return warnings


def validate_runtime_security(settings: Settings) -> None:
    """Reject an unsafe production configuration before the app serves traffic.

    This is deliberately a startup check rather than a permissive route-time
    fallback: a production instance must never silently expose the Health Hack
    model endpoints because an environment variable was omitted.
    """
    if not settings.is_production:
        return

    # The internal Admin worker has no Public Roo HTTP capabilities and does
    # not receive Public Roo's registry or simulated-patient credentials.
    if (
        getattr(settings, "ROO_SURFACE", "") == "admin"
        and bool(getattr(settings, "ROO_ADMIN_INTERNAL_ONLY", False))
    ):
        return

    api_key = (settings.SIM_PATIENT_API_KEY or "").strip()
    if len(api_key) < 32:
        raise RuntimeError(
            "SIM_PATIENT_API_KEY must be configured with at least 32 characters "
            "when ROO_ENVIRONMENT=production"
        )

    safety_salt = (settings.SIM_PATIENT_SAFETY_SALT or "").strip()
    if len(safety_salt) < 32:
        raise RuntimeError(
            "SIM_PATIENT_SAFETY_SALT must be configured with at least 32 characters "
            "when ROO_ENVIRONMENT=production"
        )

    if hmac.compare_digest(api_key.encode("utf-8"), safety_salt.encode("utf-8")):
        raise RuntimeError(
            "SIM_PATIENT_API_KEY and SIM_PATIENT_SAFETY_SALT must be distinct"
        )

    registry_key = (settings.ROO_API_KEY or "").strip()
    if len(registry_key) < 32:
        raise RuntimeError(
            "ROO_API_KEY must be configured with at least 32 characters "
            "when ROO_ENVIRONMENT=production"
        )
    if any(
        hmac.compare_digest(registry_key.encode("utf-8"), other.encode("utf-8"))
        for other in (api_key, safety_salt)
    ):
        raise RuntimeError(
            "ROO_API_KEY must be distinct from SIM_PATIENT_API_KEY and "
            "SIM_PATIENT_SAFETY_SALT"
        )

    if not (settings.OPENAI_API_KEY or "").strip():
        raise RuntimeError(
            "OPENAI_API_KEY must be configured when ROO_ENVIRONMENT=production"
        )

    timeout = float(settings.SIM_PATIENT_OPENAI_TIMEOUT_SECONDS)
    if timeout <= 0 or timeout > 20:
        raise RuntimeError(
            "SIM_PATIENT_OPENAI_TIMEOUT_SECONDS must be greater than 0 and no more than 20"
        )

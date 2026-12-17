"""Attendee keys shared by Roo's batch requests and saved retry intents."""

PROFILE_PREFIX = "profile:"


def profile_target_key(profile_id: str) -> str:
    return f"{PROFILE_PREFIX}{profile_id}"


def split_target_keys(keys: list[str]) -> tuple[list[str], tuple[str, ...]]:
    slack_ids = []
    profile_ids = []
    for key in keys:
        if key.startswith(PROFILE_PREFIX):
            profile_ids.append(key.removeprefix(PROFILE_PREFIX))
        else:
            slack_ids.append(key)
    return slack_ids, tuple(profile_ids)

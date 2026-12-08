
"""Shared validation for declared skill actions and parameters."""

from typing import Any

from .loader import Skill


def validate_action_params(
    skill: Skill,
    arguments: dict[str, Any],
    *,
    strict: bool = False,
) -> tuple[str | None, dict[str, Any]]:
    """Validate an action and return its selected, declared parameters."""
    action_names = skill.action_names()

    # Legacy skills without action schemas retain their existing parameters.
    if not action_names:
        return None, dict(arguments)

    action = arguments.get("action")
    if action not in action_names:
        raise ValueError("Invalid or missing action")

    selected = next(
        item for item in skill.actions if item.get("name") == action
    )
    action_params = selected.get("params") or {}
    declared = set(action_params)

    all_declared = {
        name
        for item in skill.actions
        for name in (item.get("params") or {})
    }

    provided = {
        key: value
        for key, value in arguments.items()
        if key != "action" and value not in (None, "", [])
    }

    cross_action = set(provided) & all_declared - declared
    if cross_action:
        raise ValueError("Parameter does not belong to selected action")

    if strict and set(provided) - declared:
        raise ValueError("Undeclared action parameter")

    params = {key: value for key, value in provided.items() if key in declared}

    for key, value in params.items():
        spec = action_params.get(key) or {}
        expected = spec.get("type", "string")

        valid_types = {
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "array": lambda v: isinstance(v, list),
            "object": lambda v: isinstance(v, dict),
        }

        if expected not in valid_types:
            raise ValueError("Unsupported parameter type")

        if not valid_types[expected](value):
            raise ValueError(f"Invalid type for parameter: {key}")

        if "enum" in spec and value not in spec["enum"]:
            raise ValueError(f"Invalid value for parameter: {key}")

        if "minimum" in spec and value < spec["minimum"]:
            raise ValueError(f"Parameter {key!r} is below its minimum")

        if "maximum" in spec and value > spec["maximum"]:
            raise ValueError(f"Parameter {key!r} exceeds its maximum")

    return action, params

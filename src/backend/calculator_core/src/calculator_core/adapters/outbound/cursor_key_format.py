"""Format of the cursor key secret, the same on every cloud."""

import json


def key_from_secret(raw: str) -> str:
    """The secret is a JSON object with a `cursor_key` field or a plain string."""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(parsed, dict):
        value = parsed.get("cursor_key")
        return value if isinstance(value, str) else ""
    return raw

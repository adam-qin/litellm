"""Copy provider diagnostics at logging boundaries; never mutate the exception."""

import json
import re
from collections.abc import Mapping
from typing import Any, Dict, Optional

from litellm._logging import redact_secrets
from litellm.constants import REDACTED_BY_LITELM_STRING as MASK

_PROMPTS = frozenset(
    {
        "input",
        "messages",
        "prompt",
        "input_value",
        "contents",
        "system",
        "instructions",
        "content",
        "flagged_input",
        "request_body",
        "output",
        "completion",
        "text",
        "arguments",
    }
)
_CREDENTIALS = frozenset(
    {
        "authorization",
        "proxy_authorization",
        "api_key",
        "apikey",
        "x_api_key",
        "user_api_key",
        "cookie",
        "set_cookie",
        "password",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "headers",
        "credentials",
        "x_auth_token",
        "private_key",
        "secret_key",
    }
)
_RESERVED = {"object", "message", "type", "param", "code", "provider_specific_fields"}
_ECHO = re.compile(r"(?i)\b(?:" + "|".join(_PROMPTS) + r""")["']?\s*[:=]""")


_SECRET_ECHO = re.compile(r"(?i)\b(?:" + "|".join(_CREDENTIALS) + r""")["']?\s*[:=]""")


def redact_error_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return MASK if _ECHO.search(value) or _SECRET_ECHO.search(value) else redact_secrets(value)


def _copy(value: Any, hide: bool, depth: int, budget: list) -> Any:
    budget[0] -= 1
    if depth > 32 or budget[0] < 0:
        raise ValueError("Provider diagnostics exceed logging limits")
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Non-string diagnostic key")
            name = key.strip().lower().replace("-", "_")
            if name in _CREDENTIALS or (hide and name in _PROMPTS):
                result[key] = MASK
            else:
                result[key] = _copy(item, hide, depth + 1, budget)
        return result
    if isinstance(value, (list, tuple)):
        return [_copy(item, hide, depth + 1, budget) for item in value]
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped.startswith(("{", "[", '"')):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return MASK
        cleaned = _copy(parsed, hide, depth + 1, budget)
        if cleaned == parsed:
            return value
        separators = (",", ":") if ": " not in stripped else (", ", ": ")
        return json.dumps(cleaned, separators=separators, ensure_ascii="\\u" in stripped)
    return redact_error_text(value) if hide or _SECRET_ECHO.search(value) else redact_secrets(value)


def safe_fields(fields: Any, hide: bool) -> Optional[Dict[str, Any]]:
    if not isinstance(fields, Mapping) or not fields:
        return None
    try:
        result = _copy(fields, hide, 0, [4096])
        json.dumps(result, allow_nan=False)
        return result
    except (TypeError, ValueError, RecursionError, OverflowError):
        return None


def relayed_provider_specific_fields(exc: object) -> Optional[Dict[str, Any]]:
    body = getattr(exc, "body", None)
    fields = {}
    if isinstance(body, dict):
        declared = body.get("provider_specific_fields")
        if isinstance(declared, dict):
            fields.update(declared)
        else:
            if isinstance(body.get("message"), str):
                fields.update((k, v) for k, v in body.items() if k not in _RESERVED)
            code = body.get("code")
            if isinstance(code, str) and code and not code.isdigit():
                fields["code"] = code
    carried = getattr(exc, "provider_specific_fields", None)
    if isinstance(carried, dict):
        fields.update(carried)
    return safe_fields(fields, hide=False)


def sanitize_error(info: Any, hide: bool) -> Any:
    if not isinstance(info, Mapping):
        return info
    result = dict(info)
    fields = safe_fields(result.pop("provider_specific_fields", None), hide)
    if fields:
        result["provider_specific_fields"] = fields
    if hide:
        for key in ("error_message", "traceback"):
            if key in result:
                result[key] = redact_error_text(result[key])
    return result


def serialized_fields(info: Mapping) -> Optional[str]:
    fields = info.get("provider_specific_fields")
    return json.dumps(fields) if fields else None

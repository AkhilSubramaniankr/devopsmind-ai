import re

_ASSIGNED_SECRET = re.compile(
    r"(?i)\b(password|passwd|secret(?:_key)?|api[_-]?key|token|gh_token)"
    r"(\s*[:=]\s*)(['\"]?)([^\s,;'\"]{4,})"
)
_AWS_ACCESS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")


def redact_sensitive_text(value: str) -> str:
    """Mask common credential formats before text is sent to local models or reports."""
    value = _ASSIGNED_SECRET.sub(r"\1\2[REDACTED]", value)
    value = _AWS_ACCESS_KEY.sub("[REDACTED_AWS_KEY]", value)
    return _BEARER_TOKEN.sub("Bearer [REDACTED]", value)

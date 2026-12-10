"""Helpers that keep secrets and attacker-controlled bytes out of the logs."""

import re
from typing import Any

# `token=<value>`, `api_key=<value>`, `password=<value>`, `secret=<value>` in URLs/forms/messages.
_TOKEN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])((?:access[_-]?token|user[_-]?token|token|api[_-]?key|key|password|passwd|secret)=)[^&\s'\"<>]+"
)
# JSON / Python-dict key-value pairs like `'UserToken': '...'` or `"password": "..."`.
_KV_SECRET_RE = re.compile(
    r"(?i)(['\"](?:access[_-]?token|user[_-]?token|token|api[_-]?key|password|passwd|secret|authorization|x-foliocast-token)['\"]\s*:\s*['\"])([^'\"]+)(['\"])"
)
# Bearer / Authorization header values.
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\bBearer\s+|Authorization\s*:\s*(?:Bearer|Basic)\s+)([A-Za-z0-9._~+/=-]+)"
)
# URL userinfo credentials `https://user:pass@host`.
_URL_USERINFO_RE = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@")
# C0 controls, DEL and C1 controls (incl. the ESC that starts ANSI sequences).
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def redact(value: Any) -> str:
    """Returns str(value) with credentials, tokens, and auth headers replaced by REDACTED."""
    text = str(value)
    text = _URL_USERINFO_RE.sub(r"\1\2:REDACTED@", text)
    text = _TOKEN_RE.sub(r"\1REDACTED", text)
    text = _KV_SECRET_RE.sub(r"\1REDACTED\3", text)
    text = _AUTH_HEADER_RE.sub(r"\1REDACTED", text)
    return text


def strip_controls(text: str) -> str:
    """Removes control characters (CR, LF, ESC, ...) from a single line."""
    return _CONTROL_RE.sub("", text)


def safe_log_lines(text: str, max_lines: int = 200) -> list[str]:
    """
    Splits untrusted text into lines and strips control characters from each,
    so a device-supplied body cannot forge log lines or inject ANSI escapes.
    Empty lines are dropped.
    """
    lines = []
    for raw in text.splitlines():
        line = strip_controls(raw.replace("\t", " ")).strip()
        if line:
            lines.append(line)
        if len(lines) >= max_lines:
            lines.append("... (truncated)")
            break
    return lines

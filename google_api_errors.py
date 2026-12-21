"""Bounded, secret-free diagnostics for Google API error responses.

Drive and Sheets share this helper so an error message carries the HTTP status
and Google's own ``error.status`` / ``error.message`` without ever echoing a
token, an API key, an Authorization header or a URL that carries a key.
"""

from __future__ import annotations

import json
import re
from typing import Any

MESSAGE_LIMIT = 300
_BODY_LIMIT = 64 * 1024
_STATUS_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_URL_PATTERN = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_SECRET_PATTERNS = (
    # Google API keys, OAuth access tokens and refresh tokens.
    re.compile(r"AIza[0-9A-Za-z_\-]{10,}"),
    re.compile(r"\bya29\.[0-9A-Za-z_\-.]+"),
    re.compile(r"\b1//[0-9A-Za-z_\-]{10,}"),
    re.compile(r"\bBearer\s+\S+", re.IGNORECASE),
    re.compile(r"\b(?:key|access_token|token|api_key)=[^\s&\"']+", re.IGNORECASE),
    re.compile(r"\bauthorization\s*:\s*\S+(?:\s+\S+)?", re.IGNORECASE),
)
DRIVE_FILE_HINT = (
    "With the drive.file scope the file must be granted to this connection through Google Picker"
)


def google_error_message(service: str, status: int, raw: bytes) -> str:
    """Return ``"<service> rejected the request: 403 PERMISSION_DENIED: ..."``."""

    google_status, google_message = _google_error_fields(raw)
    detail = str(int(status)) if isinstance(status, int) else "unknown status"
    if google_status:
        detail = f"{detail} {google_status}"
    if google_message:
        detail = f"{detail}: {google_message}"
    message = f"{service} rejected the request: {detail}"
    if status in {403, 404}:
        message = f"{message}. {DRIVE_FILE_HINT}"
    return message


def sanitize_google_text(value: str, limit: int = MESSAGE_LIMIT) -> str:
    text = " ".join(value.split())
    text = _URL_PATTERN.sub("[url removed]", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    if len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text


def _google_error_fields(raw: bytes) -> tuple[str, str]:
    if not raw or len(raw) > _BODY_LIMIT:
        return "", ""
    try:
        payload: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "", ""
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return "", ""
    status = error.get("status")
    google_status = status if isinstance(status, str) and _STATUS_PATTERN.match(status) else ""
    message = error.get("message")
    google_message = sanitize_google_text(message) if isinstance(message, str) else ""
    return google_status, google_message


__all__ = ["DRIVE_FILE_HINT", "google_error_message", "sanitize_google_text"]

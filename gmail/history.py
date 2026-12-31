"""List the messages added to a whole mailbox since a known Gmail history position."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .errors import GmailExtensionError
from .search import MAX_PROVIDER_PAGE_TOKEN_LENGTH, _provider_identifier, open_cursor, seal_cursor
from .trigger import _history_id
from .validation import identifier

if TYPE_CHECKING:
    from .transport import GmailTransport

CURSOR_DOMAIN = "flowsteward.google-workspace.gmail.changes.v1"
DEFAULT_LIMIT = 100
MAX_LIMIT = 500


def list_mailbox_changes(
    transport: GmailTransport, operation_input: Mapping[str, Any]
) -> dict[str, Any]:
    connection_ref = identifier(operation_input.get("connection_ref"), "connection_ref")
    start = identifier(operation_input.get("history_id"), "history_id")
    if len(start) > 32 or not start.isascii() or not start.isdecimal():
        raise GmailExtensionError("invalid_payload", "history_id must be a Gmail history ID")
    limit = operation_input.get("limit", DEFAULT_LIMIT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise GmailExtensionError("invalid_payload", f"limit must be between 1 and {MAX_LIMIT}")
    binding = {
        "domain": CURSOR_DOMAIN,
        "connection_ref": connection_ref,
        "history_id": start,
        "limit": limit,
    }
    page_token, latest = None, None
    cursor = operation_input.get("cursor")
    if cursor is not None and cursor != "":
        opened = open_cursor(cursor, binding)
        page_token, latest = opened.get("page_token"), opened.get("latest")
        if not isinstance(page_token, str) or not page_token or not isinstance(latest, str):
            raise GmailExtensionError("invalid_cursor", "The Gmail cursor is invalid")

    try:
        page = transport.mailbox_history(start, page_token, limit)
    except GmailExtensionError as exc:
        if exc.http_status == 404:
            # Gmail answers 404 when it no longer keeps changes since this position. The
            # position is read now, before the caller rescans, so nothing falls between.
            return {
                "messages": [],
                "history_id": _history_id(transport.profile().get("historyId")),
                "next_cursor": None,
                "history_expired": True,
            }
        if page_token and exc.http_status == 400:
            raise GmailExtensionError(
                "invalid_cursor", "Gmail no longer accepts this cursor; start again without it"
            ) from exc
        raise

    messages = _added_messages(page)
    # The first page's position is the one to continue from: mail arriving while later pages
    # are read is then listed by the next run instead of being skipped.
    latest = latest or _history_id(page.get("historyId"))
    next_token = page.get("nextPageToken")
    if not next_token:
        return {
            "messages": messages,
            "history_id": latest,
            "next_cursor": None,
            "history_expired": False,
        }
    if (
        not isinstance(next_token, str)
        or next_token == page_token
        or len(next_token) > MAX_PROVIDER_PAGE_TOKEN_LENGTH
    ):
        raise GmailExtensionError("provider_unavailable", "Gmail returned an invalid page token")
    return {
        "messages": messages,
        # Not advanced yet: saving it after a partial read must not lose the other pages.
        "history_id": start,
        "next_cursor": seal_cursor({**binding, "page_token": next_token, "latest": latest}),
        "history_expired": False,
    }


def _added_messages(page: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = page.get("history") or []
    messages: dict[str, dict[str, Any]] = {}
    if not isinstance(rows, list):
        raise GmailExtensionError("provider_unavailable", "Invalid Gmail history")
    for row in rows:
        added_rows = row.get("messagesAdded") or [] if isinstance(row, Mapping) else None
        if not isinstance(added_rows, list):
            raise GmailExtensionError("provider_unavailable", "Invalid Gmail history entry")
        for added in added_rows:
            message = added.get("message") if isinstance(added, Mapping) else None
            if not isinstance(message, Mapping):
                raise GmailExtensionError("provider_unavailable", "Invalid Gmail history entry")
            labels = message.get("labelIds") or []
            if not isinstance(labels, list) or any(not isinstance(item, str) for item in labels):
                raise GmailExtensionError("provider_unavailable", "Gmail label IDs are invalid")
            message_id = _provider_identifier(message.get("id"), "message id")
            messages[message_id] = {
                "message_id": message_id,
                "thread_id": _provider_identifier(message.get("threadId"), "thread id"),
                "label_ids": list(labels),
            }
    return list(messages.values())

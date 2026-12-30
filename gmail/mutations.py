from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .errors import GmailExtensionError
from .validation import identifier

if TYPE_CHECKING:
    from .transport import GmailTransport


MAX_LABEL_CHANGES = 100
#: System labels Gmail lets a person apply and remove; SENT and DRAFT are Gmail's own.
CHANGEABLE_SYSTEM_LABELS = frozenset(
    {
        "INBOX",
        "SPAM",
        "TRASH",
        "UNREAD",
        "STARRED",
        "IMPORTANT",
        "CATEGORY_PERSONAL",
        "CATEGORY_SOCIAL",
        "CATEGORY_PROMOTIONS",
        "CATEGORY_UPDATES",
        "CATEGORY_FORUMS",
    }
)


def normalized_message_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise GmailExtensionError("invalid_payload", "message_ids must be an array")
    result: list[str] = []
    for raw in value:
        item = str(raw or "").strip() if isinstance(raw, str) else ""
        if not item or len(item) > 512 or any(ord(char) < 32 for char in item):
            raise GmailExtensionError("invalid_payload", "message_ids contains an invalid ID")
        if item not in result:
            result.append(item)
    if not 1 <= len(result) <= 100:
        raise GmailExtensionError("invalid_payload", "message_ids must contain 1 to 100 IDs")
    return result


def suppressed(ids: list[str]) -> dict[str, Any]:
    del ids
    return {
        "results": [],
        "external_effect_status": "suppressed",
        "definitely_no_external_effect": True,
    }


def set_message_flags(
    transport: GmailTransport, operation_input: Mapping[str, Any], *, test_mode: bool
) -> dict[str, Any]:
    ids = normalized_message_ids(operation_input.get("message_ids"))
    seen = operation_input.get("seen")
    flagged = operation_input.get("flagged")
    if seen is None and flagged is None:
        raise GmailExtensionError("invalid_payload", "seen or flagged is required")
    if seen is not None and not isinstance(seen, bool):
        raise GmailExtensionError("invalid_payload", "seen must be a boolean")
    if flagged is not None and not isinstance(flagged, bool):
        raise GmailExtensionError("invalid_payload", "flagged must be a boolean")
    if test_mode:
        return suppressed(ids)
    add: list[str] = []
    remove: list[str] = []
    if seen is not None:
        (remove if seen else add).append("UNREAD")
    if flagged is not None:
        (add if flagged else remove).append("STARRED")
    return _batch_result(transport, ids, add, remove)


def move_messages(
    transport: GmailTransport, operation_input: Mapping[str, Any], *, test_mode: bool
) -> dict[str, Any]:
    ids = normalized_message_ids(operation_input.get("message_ids"))
    source = _label(operation_input.get("source_label_id"))
    target = _label(operation_input.get("target_label_id"))
    if source == target:
        raise GmailExtensionError("invalid_payload", "Source and target labels must differ")
    if test_mode:
        return suppressed(ids)
    labels_payload = transport.labels()
    rows = labels_payload.get("labels")
    if not isinstance(rows, list):
        raise GmailExtensionError("provider_unavailable", "Gmail returned invalid labels")
    eligible = {
        str(row.get("id"))
        for row in rows
        if isinstance(row, Mapping)
        and (str(row.get("id")) == "INBOX" or str(row.get("type")).lower() == "user")
    }
    if source not in eligible or target not in eligible:
        raise GmailExtensionError("label_ineligible", "Selected Gmail label cannot be moved")
    return _batch_result(transport, ids, [target], [source])


def modify_message_labels(
    transport: GmailTransport, operation_input: Mapping[str, Any], *, test_mode: bool
) -> dict[str, Any]:
    ids = normalized_message_ids(operation_input.get("message_ids"))
    add = _label_ids(operation_input.get("add_label_ids"), "add_label_ids")
    remove = _label_ids(operation_input.get("remove_label_ids"), "remove_label_ids")
    if not add and not remove:
        raise GmailExtensionError(
            "invalid_payload", "add_label_ids or remove_label_ids must contain a label ID"
        )
    if set(add) & set(remove):
        raise GmailExtensionError("invalid_payload", "The same label cannot be added and removed")
    if test_mode:
        return suppressed(ids)
    types = {row["label_id"]: row["label_type"] for row in _label_rows(transport)}
    for label_id in (*add, *remove):
        if label_id in CHANGEABLE_SYSTEM_LABELS:
            continue
        if label_id not in types:
            raise GmailExtensionError(
                "label_not_found", "A label ID does not exist in this Gmail account"
            )
        if types[label_id] != "user":
            raise GmailExtensionError(
                "label_ineligible", "Gmail manages one of these labels itself; it cannot be changed"
            )
    return _batch_result(transport, ids, add, remove)


def create_label(
    transport: GmailTransport | None, operation_input: Mapping[str, Any], *, test_mode: bool
) -> dict[str, Any]:
    name = identifier(operation_input.get("name"), "name")
    if test_mode:
        return {
            "label_id": "",
            "name": name,
            "created": False,
            "external_effect_status": "suppressed",
            "definitely_no_external_effect": True,
        }
    if transport is None:
        raise GmailExtensionError("internal_error", "Gmail transport is unavailable")
    # A workflow that runs again must get the label it created before, not an error.
    existing = _user_label(transport, name)
    if existing is None:
        try:
            created = transport.create_label(name)
        except GmailExtensionError as exc:
            if exc.http_status is None and exc.code in {
                "response_too_large",
                "provider_unavailable",
            }:
                raise _label_outcome_unknown() from exc
            # Another run may have created the same label in between.
            if exc.code != "label_name_conflict" or (
                (existing := _user_label(transport, name)) is None
            ):
                raise
        else:
            label_id = created.get("id")
            if not isinstance(label_id, str) or not label_id:
                raise _label_outcome_unknown()
            return _label_result(label_id, str(created.get("name") or name), created=True)
    return _label_result(existing["label_id"], existing["name"], created=False)


def _label_result(label_id: str, name: str, *, created: bool) -> dict[str, Any]:
    return {
        "label_id": label_id,
        "name": name,
        "created": created,
        "external_effect_status": "succeeded",
        "definitely_no_external_effect": False,
    }


def _label_outcome_unknown() -> GmailExtensionError:
    return GmailExtensionError(
        "timeout_unknown",
        "Gmail accepted the request but its answer could not be read; the label may exist. "
        "Running the step again is safe.",
        ambiguous=True,
        failure_class="provider",
        retryable=False,
        definitely_no_external_effect=False,
        external_effect_status="timeout_unknown",
    )


def _user_label(transport: GmailTransport, name: str) -> dict[str, str] | None:
    # Gmail label names are unique without regard to letter case.
    wanted = name.casefold()
    for row in _label_rows(transport):
        if row["label_type"] == "user" and row["name"].casefold() == wanted:
            return row
    return None


def _label_rows(transport: GmailTransport) -> list[dict[str, str]]:
    rows = transport.labels().get("labels")
    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
        raise GmailExtensionError("provider_unavailable", "Gmail returned invalid labels")
    return [
        {
            "label_id": str(row.get("id") or ""),
            "name": str(row.get("name") or ""),
            "label_type": str(row.get("type") or "").lower(),
        }
        for row in rows
    ]


def _label_ids(value: Any, field: str) -> list[str]:
    if value is None or value == "":
        return []
    if not isinstance(value, list) or len(value) > MAX_LABEL_CHANGES:
        raise GmailExtensionError(
            "invalid_payload", f"{field} must be an array of at most {MAX_LABEL_CHANGES} label IDs"
        )
    return list(dict.fromkeys(_label(item) for item in value))


def delete_messages(
    transport: GmailTransport, operation_input: Mapping[str, Any], *, test_mode: bool
) -> dict[str, Any]:
    ids = normalized_message_ids(operation_input.get("message_ids"))
    if test_mode:
        return suppressed(ids)
    results: list[dict[str, str]] = []
    for index, message_id in enumerate(ids):
        try:
            transport.trash(message_id)
            results.append({"message_id": message_id, "status": "succeeded"})
        except GmailExtensionError as exc:
            if exc.ambiguous or exc.code == "timeout_unknown":
                results.append({"message_id": message_id, "status": "timeout_unknown"})
                results.extend(
                    {
                        "message_id": remaining,
                        "status": "not_attempted_after_timeout_unknown",
                    }
                    for remaining in ids[index + 1 :]
                )
                return _aggregate(results)
            results.append({"message_id": message_id, "status": "failed"})
    return _aggregate(results)


def _batch_result(
    transport: GmailTransport,
    ids: list[str],
    add: list[str],
    remove: list[str],
) -> dict[str, Any]:
    try:
        transport.batch_modify(ids, add, remove)
    except GmailExtensionError as exc:
        status = "timeout_unknown" if exc.ambiguous or exc.code == "timeout_unknown" else "failed"
        return _aggregate([{"message_id": item, "status": status} for item in ids])
    return _aggregate([{"message_id": item, "status": "succeeded"} for item in ids])


def _aggregate(results: list[dict[str, str]]) -> dict[str, Any]:
    statuses = {row["status"] for row in results}
    if "timeout_unknown" in statuses:
        aggregate = "timeout_unknown"
    elif statuses == {"succeeded"}:
        aggregate = "succeeded"
    elif "succeeded" in statuses:
        aggregate = "timeout_unknown"
    else:
        aggregate = "failed"
    return {
        "results": results,
        "external_effect_status": aggregate,
        "definitely_no_external_effect": not (
            "succeeded" in statuses or "timeout_unknown" in statuses
        ),
    }


def _label(value: Any) -> str:
    label = str(value or "").strip() if isinstance(value, str) else ""
    if not label or len(label) > 512 or any(ord(char) < 32 for char in label):
        raise GmailExtensionError("invalid_payload", "Gmail label ID is invalid")
    return label

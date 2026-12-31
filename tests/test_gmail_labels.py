from __future__ import annotations

import io
from urllib.error import HTTPError

import pytest

from gmail.errors import GmailExtensionError
from gmail.mutations import create_label, modify_message_labels
from gmail.transport import GmailTransport


class Labels:
    def __init__(self, *names: str, conflict: bool = False) -> None:
        self.rows = [{"id": "INBOX", "name": "INBOX", "type": "system"}]
        self.rows += [{"id": "SENT", "name": "SENT", "type": "system"}]
        self.rows += [{"id": f"L-{name}", "name": name, "type": "user"} for name in names]
        self.conflict = conflict
        self.created: list[str] = []
        self.modified: list[tuple] = []

    def labels(self):
        return {"labels": list(self.rows)}

    def create_label(self, name):
        self.created.append(name)
        if self.conflict:
            self.rows.append({"id": "L-race", "name": name, "type": "user"})
            raise GmailExtensionError("label_name_conflict", "conflict", http_status=409)
        return {"id": "L-new", "name": name, "type": "user"}

    def batch_modify(self, ids, add, remove):
        self.modified.append((ids, add, remove))


def _modify(transport, **extra):
    return modify_message_labels(transport, {"message_ids": ["a", "b"], **extra}, test_mode=False)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"add_label_ids": ["L-Done"]}, (["a", "b"], ["L-Done"], [])),
        ({"remove_label_ids": ["INBOX"], "add_label_ids": []}, (["a", "b"], [], ["INBOX"])),
        (
            {"add_label_ids": ["L-Done", "L-Done"], "remove_label_ids": ["UNREAD"]},
            (["a", "b"], ["L-Done"], ["UNREAD"]),
        ),
    ],
)
def test_labels_are_added_and_removed_independently(extra, expected) -> None:
    transport = Labels("Done")
    result = _modify(transport, **extra)
    assert transport.modified == [expected]
    assert result["external_effect_status"] == "succeeded"


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ({}, "invalid_payload"),
        ({"add_label_ids": "L-Done"}, "invalid_payload"),
        ({"add_label_ids": ["L-Done"], "remove_label_ids": ["L-Done"]}, "invalid_payload"),
        ({"add_label_ids": ["L-missing"]}, "label_not_found"),
        ({"remove_label_ids": ["SENT"]}, "label_ineligible"),
    ],
)
def test_unusable_label_changes_are_refused_before_gmail_changes(extra, code) -> None:
    transport = Labels("Done")
    with pytest.raises(GmailExtensionError) as error:
        _modify(transport, **extra)
    assert error.value.code == code
    assert transport.modified == []


def test_label_is_created() -> None:
    result = create_label(
        Labels(),  # type: ignore[arg-type]
        {"name": " Support/Waiting "},
        test_mode=False,
    )
    assert (result["label_id"], result["name"], result["created"]) == (
        "L-new",
        "Support/Waiting",
        True,
    )


def test_existing_label_is_returned_without_creating_another() -> None:
    transport = Labels("Waiting")
    result = create_label(
        transport,  # type: ignore[arg-type]
        {"name": "waiting"},
        test_mode=False,
    )
    assert (result["label_id"], result["name"], result["created"]) == (
        "L-Waiting",
        "Waiting",
        False,
    )
    assert transport.created == []


def test_label_created_by_a_parallel_run_is_returned() -> None:
    result = create_label(
        Labels(conflict=True),  # type: ignore[arg-type]
        {"name": "Waiting"},
        test_mode=False,
    )
    assert (result["label_id"], result["created"]) == ("L-race", False)


def test_test_run_creates_nothing() -> None:
    result = create_label(None, {"name": "Waiting"}, test_mode=True)
    assert result["external_effect_status"] == "suppressed"


@pytest.mark.parametrize(
    ("status", "code"),
    [(400, "invalid_payload"), (409, "label_name_conflict"), (503, "timeout_unknown")],
)
def test_label_creation_errors_are_classified(status, code) -> None:
    def failed(request, **_kwargs):
        raise HTTPError(request.full_url, status, "private", {}, io.BytesIO(b"{}"))

    transport = GmailTransport("token", opener=failed)
    with pytest.raises(GmailExtensionError) as error:
        transport.create_label("Waiting")
    assert error.value.code == code

from __future__ import annotations

import pytest

from gmail.errors import GmailExtensionError
from gmail.history import list_mailbox_changes


def _added(message_id: str, *labels: str) -> dict:
    return {
        "messagesAdded": [
            {"message": {"id": message_id, "threadId": f"t-{message_id}", "labelIds": list(labels)}}
        ]
    }


class History:
    def __init__(self, pages=(), *, error: GmailExtensionError | None = None) -> None:
        self.pages = list(pages)
        self.error = error
        self.calls: list[tuple] = []

    def mailbox_history(self, history_id, page_token, limit):
        self.calls.append((history_id, page_token, limit))
        if self.error:
            raise self.error
        return self.pages.pop(0)

    def profile(self):
        return {"historyId": "900"}


def _run(transport, **extra):
    return list_mailbox_changes(
        transport, {"connection_ref": "gmail-a", "history_id": "100", **extra}
    )


def test_sent_and_inbox_messages_are_listed_once_with_labels() -> None:
    transport = History(
        [{"historyId": "120", "history": [_added("a", "INBOX"), _added("b", "SENT"), _added("a")]}]
    )
    result = _run(transport)
    assert [(row["message_id"], row["thread_id"]) for row in result["messages"]] == [
        ("a", "t-a"),
        ("b", "t-b"),
    ]
    assert result["messages"][1]["label_ids"] == ["SENT"]
    assert result["history_id"] == "120"
    assert result["next_cursor"] is None
    assert result["history_expired"] is False


def test_position_advances_only_after_the_last_page_and_to_the_first_pages_position() -> None:
    transport = History(
        [
            {"historyId": "120", "history": [_added("a")], "nextPageToken": "p2"},
            {"historyId": "150", "history": [_added("b")]},
        ]
    )
    first = _run(transport, limit=1)
    assert first["history_id"] == "100"
    second = _run(transport, limit=1, cursor=first["next_cursor"])
    # Mail that arrived between the pages (after 120) is listed by the next run.
    assert second["history_id"] == "120"
    assert transport.calls == [("100", None, 1), ("100", "p2", 1)]


def test_no_changes_returns_the_current_position() -> None:
    result = _run(History([{"historyId": "101"}]), cursor="")
    assert (result["messages"], result["history_id"]) == ([], "101")


def test_expired_history_is_a_result_with_a_fresh_position() -> None:
    error = GmailExtensionError("message_not_found", "gone", http_status=404)
    assert _run(History(error=error)) == {
        "messages": [],
        "history_id": "900",
        "next_cursor": None,
        "history_expired": True,
    }


def test_a_cursor_of_another_request_is_refused() -> None:
    page = {"historyId": "120", "nextPageToken": "p2"}
    cursor = _run(History([page]))["next_cursor"]
    for changed in ({"history_id": "101"}, {"limit": 5}, {"connection_ref": "gmail-b"}):
        transport = History([page])
        with pytest.raises(GmailExtensionError) as error:
            _run(transport, cursor=cursor, **changed)
        assert error.value.code == "invalid_cursor"
        assert transport.calls == []


@pytest.mark.parametrize("extra", [{"history_id": "12a"}, {"limit": 0}, {"limit": 501}])
def test_invalid_input_is_refused(extra) -> None:
    transport = History()
    with pytest.raises(GmailExtensionError) as error:
        _run(transport, **extra)
    assert error.value.code == "invalid_payload"


def test_other_provider_failures_are_not_reported_as_expired() -> None:
    transport = History(error=GmailExtensionError("rate_limited", "slow", http_status=429))
    with pytest.raises(GmailExtensionError) as error:
        _run(transport)
    assert error.value.code == "rate_limited"

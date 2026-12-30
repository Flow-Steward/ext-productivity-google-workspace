from __future__ import annotations

import base64
import io
import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import ROOT_STEP_SCOPE

from gmail import raw
from gmail.errors import GmailExtensionError
from gmail.operations import handle_payload
from gmail.raw import get_raw_message, send_raw_message
from gmail.transport import MAX_SEND_RAW_BYTES, GmailTransport

EML = (
    b"To: customer@example.com\r\nSubject: Re: Order\r\n"
    b"In-Reply-To: <a@example.com>\r\nReferences: <a@example.com>\r\n\r\nHello\r\n"
)


def _root(size: int = len(EML), **runtime) -> dict:
    return {
        "runtime_context": {**ROOT_STEP_SCOPE, **runtime},
        "artifacts": {
            "inputs": [
                {
                    "artifact_id": "mail",
                    "artifact_handle": "artifact:mail",
                    "role": "input",
                    "binding_key": raw.INPUT_BINDING_KEY,
                    "content_type": "message/rfc822",
                    "size_bytes": size,
                    "access": {
                        "transport": "presigned_url",
                        "mode": "read",
                        "download_url": "https://artifacts.example.test/mail",
                        "max_size_bytes": size,
                    },
                }
            ]
        },
    }


def _send(transport, content: bytes = EML, *, test_mode=False, root=None, **extra):
    return send_raw_message(
        transport,
        root or _root(len(content)),
        {"connection_ref": "gmail-a", "email_artifact_handle": "artifact:mail", **extra},
        test_mode=test_mode,
        artifact_streamer=lambda *_a, **_k: iter([content[:10], content[10:]]),
    )


class Opener:
    def __init__(self, answer: bytes = b'{"id":"m2","threadId":"t1"}') -> None:
        self.answer = answer
        self.requests: list = []

    def __call__(self, request, **_kwargs):
        self.requests.append(request)
        return io.BytesIO(self.answer)


def _failing(status: int):
    def failed(request, **_kwargs):
        raise HTTPError(request.full_url, status, "private", {}, io.BytesIO(b"{}"))

    return failed


def test_original_email_is_written_byte_for_byte_with_thread_and_labels(monkeypatch) -> None:
    content = b"Subject: photos\r\n\r\n" + bytes(range(256)) * 700
    opener = Opener(
        json.dumps(
            {
                "id": "m1",
                "threadId": "t1",
                "labelIds": ["INBOX", "UNREAD"],
                "historyId": "77",
                "internalDate": "1724587200000",
                "raw": base64.urlsafe_b64encode(content).decode().rstrip("="),
            }
        ).encode()
    )
    monkeypatch.setattr(raw, "_output_grant_limit", lambda _payload, _key: 1024 * 1024)
    written: list[bytes] = []

    result = get_raw_message(
        GmailTransport("token", opener=opener),
        {},
        {"message_id": "m1"},
        artifact_writer=lambda _root, chunks, **_k: (
            written.append(b"".join(chunks)) or {"artifact_handle": "artifact:eml"}  # type: ignore[func-returns-value]
        ),
    )

    assert written == [content]
    assert parse_qs(urlsplit(opener.requests[0].full_url).query)["format"] == ["raw"]
    assert result["email_artifact_handle"] == "artifact:eml"
    assert (result["thread_id"], result["label_ids"]) == ("t1", ["INBOX", "UNREAD"])
    assert (result["history_id"], result["size_bytes"]) == ("77", len(content))
    assert "raw" not in result


def test_original_email_larger_than_the_grant_is_refused(monkeypatch) -> None:
    opener = Opener(
        json.dumps(
            {
                "id": "m1",
                "threadId": "t1",
                "internalDate": "0",
                "raw": base64.urlsafe_b64encode(b"x" * 50).decode(),
            }
        ).encode()
    )
    monkeypatch.setattr(raw, "_output_grant_limit", lambda _payload, _key: 10)
    transport = GmailTransport("token", opener=opener)

    with pytest.raises(GmailExtensionError) as error:
        get_raw_message(
            transport,
            {},
            {"message_id": "m1"},
            artifact_writer=lambda _root, chunks, **_k: {"artifact_handle": b"".join(chunks)},
        )

    assert error.value.code == "message_too_large"


def test_email_is_uploaded_unchanged_next_to_its_thread_id() -> None:
    opener = Opener()

    result = _send(GmailTransport("token", opener=opener), thread_id="t1")

    [request] = opener.requests
    url = urlsplit(request.full_url)
    assert url.path == "/upload/gmail/v1/users/me/messages/send"
    assert parse_qs(url.query)["uploadType"] == ["multipart"]
    content_type = request.get_header("Content-type")
    assert content_type.startswith("multipart/related; boundary=")
    boundary = content_type.split("boundary=")[1].encode()
    _, metadata, email_part, end = request.data.split(b"--" + boundary)
    assert json.loads(metadata.split(b"\r\n\r\n", 1)[1]) == {"threadId": "t1"}
    head, body = email_part.split(b"\r\n\r\n", 1)
    assert head.strip() == b"Content-Type: message/rfc822"
    assert body == EML + b"\r\n"
    assert end == b"--\r\n"
    assert result == {
        "message_id": "m2",
        "thread_id": "t1",
        "external_effect_status": "succeeded",
        "definitely_no_external_effect": False,
    }


@pytest.mark.parametrize("blank", [{}, {"thread_id": None}, {"thread_id": ""}])
def test_without_a_thread_no_thread_id_is_sent(blank) -> None:
    opener = Opener()
    _send(GmailTransport("token", opener=opener), **blank)
    assert b"threadId" not in opener.requests[0].data


@pytest.mark.parametrize(
    ("status", "code", "ambiguous"),
    [
        (400, "invalid_payload", False),
        (404, "thread_not_found", False),
        (429, "rate_limited", False),
        (503, "timeout_unknown", True),
    ],
)
def test_gmail_send_failures_say_whether_the_email_may_have_left(status, code, ambiguous) -> None:
    transport = GmailTransport("token", opener=_failing(status))
    with pytest.raises(GmailExtensionError) as error:
        _send(transport, thread_id="t1")
    assert (error.value.code, error.value.ambiguous) == (code, ambiguous)


@pytest.mark.parametrize("answer", [b"not json", b"{}"])
def test_an_unreadable_success_answer_is_timeout_unknown(answer) -> None:
    transport = GmailTransport("token", opener=Opener(answer))
    with pytest.raises(GmailExtensionError) as error:
        _send(transport)
    assert error.value.code == "timeout_unknown"
    assert error.value.definitely_no_external_effect is False


@pytest.mark.parametrize(
    "content",
    [b"", b"%PDF-1.7 binary", b"Subject: no recipient\r\n\r\nHi", b"\r\nTo: a@example.com\r\n\r\n"],
)
def test_a_file_without_an_email_recipient_is_refused_before_gmail(content) -> None:
    opener = Opener()
    transport = GmailTransport("token", opener=opener)
    with pytest.raises(GmailExtensionError) as error:
        _send(transport, content)
    assert error.value.code == "invalid_payload"
    assert opener.requests == []


def test_unix_line_endings_and_bcc_only_are_sendable() -> None:
    result = _send(None, b"Bcc: a@example.com\nSubject: x\n\nHi", test_mode=True)
    assert result["external_effect_status"] == "suppressed"


def test_size_limit_is_gmails_and_is_checked_before_reading() -> None:
    assert MAX_SEND_RAW_BYTES == 35 * 1024 * 1024
    root = _root(MAX_SEND_RAW_BYTES + 1)
    with pytest.raises(GmailExtensionError) as error:
        _send(None, root=root)
    assert error.value.code == "message_too_large"


def test_a_truncated_input_file_is_never_sent() -> None:
    opener = Opener()
    transport = GmailTransport("token", opener=opener)
    root = _root(len(EML) + 5)
    with pytest.raises(GmailExtensionError) as error:
        _send(transport, root=root)
    assert error.value.code == "artifact_input_unavailable"
    assert opener.requests == []


def test_host_suppressed_test_run_needs_no_file() -> None:
    root = {"runtime_context": {"_host_test_mode_suppression": True}}
    assert _send(None, test_mode=True, root=root)["external_effect_status"] == "suppressed"


def test_failed_send_reports_effect_facts_through_the_envelope(monkeypatch) -> None:
    monkeypatch.setattr(raw, "_input_email", lambda *_a: EML)
    payload = {
        "mode": "action",
        "action": {
            "action_id": "send_raw_message",
            "input": {"connection_ref": "gmail-a", "email_artifact_handle": "artifact:mail"},
            "target": {
                "connection": {
                    "connection_id": "gmail-a",
                    "connection_type_id": "google_gmail_account",
                    "secrets": {"access_token": "selected-test-token"},
                }
            },
        },
        "runtime_context": dict(ROOT_STEP_SCOPE),
    }
    response = handle_payload(
        payload, transport_factory=lambda token: GmailTransport(token, opener=_failing(502))
    )
    assert response["error_code"] == "timeout_unknown"
    assert response["external_effect_status"] == "timeout_unknown"
    assert response["definitely_no_external_effect"] is False

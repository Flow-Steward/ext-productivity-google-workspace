from __future__ import annotations

import base64
import io
import json
from email import message_from_bytes, policy
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import pytest
from conftest import HOST_CONTRACT_VERSION, ROOT_STEP_SCOPE

from gmail.errors import GmailExtensionError
from gmail.operations import handle_payload
from gmail.send import MAX_RECIPIENTS, build_raw_message, send_gmail_message
from gmail.transport import GmailTransport

BASE_INPUT = {
    "connection_ref": "gmail-a",
    "to": ["customer@example.com"],
    "subject": "Order received",
    "text_body": "Thank you for your order.",
}


def _decode(raw: str):
    return message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


def _payload(operation_input: dict, *, test_mode: bool = False) -> dict:
    return {
        "contract_version": HOST_CONTRACT_VERSION,
        "mode": "action",
        "action": {
            "action_id": "send_gmail_message",
            "input": operation_input,
            "target": {
                "connection": {
                    "connection_id": "gmail-a",
                    "connection_type_id": "google_gmail_account",
                    "secrets": {"access_token": "selected-test-token"},
                }
            },
        },
        "runtime_context": {**ROOT_STEP_SCOPE, "test_mode": test_mode},
    }


class RecordingOpener:
    def __init__(self, body: bytes = b'{"id":"msg-1","threadId":"thread-1"}') -> None:
        self.body = body
        self.requests: list = []

    def __call__(self, request, **_kwargs):
        self.requests.append(request)
        return io.BytesIO(self.body)


def _failing_opener(status: int, reasons: tuple[str, ...] = (), headers: dict | None = None):
    body = json.dumps({"error": {"errors": [{"reason": reason} for reason in reasons]}}).encode()

    def failed(request, **_kwargs):
        raise HTTPError(request.full_url, status, "private detail", headers or {}, io.BytesIO(body))

    return failed


def test_builds_utf8_plain_text_message_with_encoded_headers() -> None:
    message = _decode(
        build_raw_message(
            {
                **BASE_INPUT,
                "to": ["Иван Петров <ivan@example.com>", "ann@example.com"],
                "cc": ["team@example.com"],
                "reply_to": "support@example.com",
                "subject": "Заказ №42 получен",
                "text_body": "Спасибо за заказ.",
            }
        )
    )

    assert message.get_content_type() == "text/plain"
    assert message.get_content_charset() == "utf-8"
    assert message.get_content().strip() == "Спасибо за заказ."
    assert str(message["Subject"]) == "Заказ №42 получен"
    assert [address.addr_spec for address in message["To"].addresses] == [
        "ivan@example.com",
        "ann@example.com",
    ]
    assert message["To"].addresses[0].display_name == "Иван Петров"
    assert str(message["Cc"]) == "team@example.com"
    assert str(message["Reply-To"]) == "support@example.com"
    assert message["Bcc"] is None
    assert message["From"] is None


def test_raw_headers_are_ascii_and_use_rfc2047_for_unicode() -> None:
    raw = base64.urlsafe_b64decode(
        build_raw_message({**BASE_INPUT, "subject": "Привет", "to": ["Ян <yan@example.com>"]})
    )
    head = raw.split(b"\r\n\r\n", 1)[0]

    assert head.isascii()
    assert b"Subject: =?utf-8?" in head
    assert b"\r\n" in raw


def test_html_body_produces_multipart_alternative_with_text_first() -> None:
    message = _decode(
        build_raw_message(
            {**BASE_INPUT, "bcc": ["archive@example.com"], "html_body": "<p>Thank you</p>"}
        )
    )

    assert message.get_content_type() == "multipart/alternative"
    parts = list(message.iter_parts())
    assert [part.get_content_type() for part in parts] == ["text/plain", "text/html"]
    assert parts[1].get_content().strip() == "<p>Thank you</p>"
    assert str(message["Bcc"]) == "archive@example.com"


def test_quoted_display_name_with_comma_is_one_address() -> None:
    message = _decode(build_raw_message({**BASE_INPUT, "to": ['"Lee, Ann" <ann@example.com>']}))

    [address] = message["To"].addresses
    assert (address.display_name, address.addr_spec) == ("Lee, Ann", "ann@example.com")


def test_duplicate_recipients_are_sent_once() -> None:
    message = _decode(
        build_raw_message({**BASE_INPUT, "to": ["a@example.com", "A@Example.com", "b@example.com"]})
    )

    assert [address.addr_spec for address in message["To"].addresses] == [
        "a@example.com",
        "b@example.com",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subject", "Hello\r\nBcc: victim@example.com"),
        ("subject", "Hello\nX-Injected: 1"),
        ("subject", "Hello\rX-Injected: 1"),
        ("to", ["customer@example.com\r\nBcc: victim@example.com"]),
        ("cc", ["team@example.com\nX-Injected: 1"]),
        ("bcc", ["archive@example.com\r"]),
        ("reply_to", "support@example.com\r\nBcc: victim@example.com"),
        ("subject", "Tab\tand\x00null"),
    ],
)
def test_header_injection_is_rejected(field: str, value) -> None:
    with pytest.raises(GmailExtensionError) as exc_info:
        build_raw_message({**BASE_INPUT, field: value})

    assert exc_info.value.code == "invalid_payload"
    assert "victim" not in exc_info.value.message


@pytest.mark.parametrize(
    "operation_input",
    [
        {**BASE_INPUT, "to": []},
        {**BASE_INPUT, "to": "customer@example.com"},
        {**BASE_INPUT, "to": [42]},
        {**BASE_INPUT, "to": ["not-an-address"]},
        {**BASE_INPUT, "to": ["a@example.com, b@example.com"]},
        {**BASE_INPUT, "to": ["user@localhost"]},
        {**BASE_INPUT, "to": ["user@exa mple.com"]},
        {**BASE_INPUT, "to": ["us er@example.com"]},
        {**BASE_INPUT, "to": ["Ann <ann@example.com> extra"]},
        {**BASE_INPUT, "to": ["Ann <ann@exa mple.com>"]},
        {**BASE_INPUT, "to": ["пользователь@example.com"]},
        {**BASE_INPUT, "to": ["x" * 330 + "@example.com"]},
        {**BASE_INPUT, "cc": "team@example.com"},
        {**BASE_INPUT, "reply_to": ["support@example.com"]},
        {**BASE_INPUT, "subject": "   "},
        {**BASE_INPUT, "subject": "x" * 501},
        {**BASE_INPUT, "text_body": ""},
        {**BASE_INPUT, "text_body": 5},
        {**BASE_INPUT, "html_body": ["<p>"]},
        {**BASE_INPUT, "text_body": "x" * (1024 * 1024 + 1)},
        {
            **BASE_INPUT,
            "to": [f"to{index}@example.com" for index in range(60)],
            "cc": [f"cc{index}@example.com" for index in range(MAX_RECIPIENTS - 59)],
        },
    ],
)
def test_invalid_inputs_are_rejected_before_any_request(operation_input: dict) -> None:
    opener = RecordingOpener()

    response = handle_payload(
        _payload(operation_input),
        transport_factory=lambda token: GmailTransport(token, opener=opener),
    )

    assert response["ok"] is False
    assert response["error_code"] == "invalid_payload"
    assert response["external_effect_status"] == "failed"
    assert response["definitely_no_external_effect"] is True
    assert opener.requests == []


def test_send_posts_raw_message_to_users_messages_send() -> None:
    opener = RecordingOpener()

    response = handle_payload(
        _payload({**BASE_INPUT, "html_body": "<b>Thanks</b>"}),
        transport_factory=lambda token: GmailTransport(token, opener=opener),
    )

    assert response == {
        "ok": True,
        "result": {
            "message_id": "msg-1",
            "thread_id": "thread-1",
            "external_effect_status": "succeeded",
            "definitely_no_external_effect": False,
        },
        "external_effect_status": "succeeded",
        "definitely_no_external_effect": False,
    }
    [request] = opener.requests
    url = urlsplit(request.full_url)
    assert request.get_method() == "POST"
    assert (url.scheme, url.hostname, url.path) == (
        "https",
        "gmail.googleapis.com",
        "/gmail/v1/users/me/messages/send",
    )
    assert request.get_header("Authorization") == "Bearer selected-test-token"
    body = json.loads(request.data)
    assert set(body) == {"raw"}
    message = _decode(body["raw"])
    assert str(message["To"]) == "customer@example.com"
    assert message.get_content_type() == "multipart/alternative"


def test_test_mode_validates_but_never_contacts_gmail() -> None:
    def transport_factory(_token):
        raise AssertionError("test mode must not create a Gmail transport")

    response = handle_payload(
        _payload(BASE_INPUT, test_mode=True), transport_factory=transport_factory
    )

    assert response == {
        "ok": True,
        "result": {
            "message_id": "",
            "thread_id": "",
            "external_effect_status": "suppressed",
            "definitely_no_external_effect": True,
        },
        "external_effect_status": "suppressed",
        "definitely_no_external_effect": True,
    }
    invalid = handle_payload(
        _payload({**BASE_INPUT, "subject": "a\r\nb"}, test_mode=True),
        transport_factory=transport_factory,
    )
    assert invalid["error_code"] == "invalid_payload"


def test_workflow_test_run_through_dispatcher_is_suppressed() -> None:
    from dispatcher import dispatch_runtime

    payload = _payload(BASE_INPUT, test_mode=True)
    payload["host"] = {
        "contract_version": HOST_CONTRACT_VERSION,
        "operation": "command",
        "scope": {
            "account_id": "account-a",
            "project_id": "project-a",
            "job_id": "job-a",
            **ROOT_STEP_SCOPE,
        },
        "principal": {"actor_type": "user", "actor_id": "user-a"},
    }

    response = dispatch_runtime(payload)

    assert response["ok"] is True
    assert response["external_effect_status"] == "suppressed"


def test_missing_send_scope_asks_to_reconnect_and_allow_sending() -> None:
    opener = _failing_opener(403, ("insufficientPermissions",))

    response = handle_payload(
        _payload(BASE_INPUT),
        transport_factory=lambda token: GmailTransport(token, opener=opener),
    )

    assert response["ok"] is False
    assert response["error_code"] == "authorization_required"
    assert "Reconnect" in response["error"]
    assert "send email" in response["error"]
    assert response["external_effect_status"] == "failed"
    assert response["definitely_no_external_effect"] is True
    assert "private detail" not in json.dumps(response)


@pytest.mark.parametrize(
    ("status", "reasons", "code", "retryable"),
    [
        (429, ("rateLimitExceeded",), "rate_limited", True),
        (403, ("dailyLimitExceeded",), "rate_limited", False),
        (403, ("quotaExceeded",), "rate_limited", False),
        (400, ("invalidArgument",), "invalid_payload", False),
        (400, (), "invalid_payload", False),
        (400, ("failedPrecondition",), "mailbox_unusable", False),
        (403, ("accessNotConfigured",), "gmail_api_disabled", False),
        (401, ("authError",), "authorization_required", False),
        (404, (), "provider_unavailable", False),
    ],
)
def test_gmail_rejections_map_to_known_codes_without_effect(
    status: int, reasons: tuple[str, ...], code: str, retryable: bool
) -> None:
    response = handle_payload(
        _payload(BASE_INPUT),
        transport_factory=lambda token: GmailTransport(
            token, opener=_failing_opener(status, reasons, {"Retry-After": "7"})
        ),
    )

    assert response["ok"] is False
    assert response["error_code"] == code
    assert response["external_effect_status"] == "failed"
    assert response["definitely_no_external_effect"] is True
    assert response["retryable"] is retryable
    assert response["http_status"] == status


@pytest.mark.parametrize("status", [500, 503, 408])
def test_server_error_after_send_is_an_unknown_outcome(status: int) -> None:
    response = handle_payload(
        _payload(BASE_INPUT),
        transport_factory=lambda token: GmailTransport(token, opener=_failing_opener(status)),
    )

    assert response["error_code"] == "timeout_unknown"
    assert response["external_effect_status"] == "timeout_unknown"
    assert response["definitely_no_external_effect"] is False
    assert response["retryable"] is False


def test_network_failure_after_send_is_an_unknown_outcome() -> None:
    def failed(*_args, **_kwargs):
        raise URLError("private provider detail")

    response = handle_payload(
        _payload(BASE_INPUT),
        transport_factory=lambda token: GmailTransport(token, opener=failed),
    )

    assert response["error_code"] == "timeout_unknown"
    assert response["external_effect_status"] == "timeout_unknown"
    assert response["definitely_no_external_effect"] is False


@pytest.mark.parametrize(
    "body",
    [b"not json", b'{"threadId":"thread-1"}', b"x" * (64 * 1024 + 1)],
)
def test_unreadable_success_answer_reports_that_email_may_be_sent(body: bytes) -> None:
    response = handle_payload(
        _payload(BASE_INPUT),
        transport_factory=lambda token: GmailTransport(token, opener=RecordingOpener(body)),
    )

    assert response["ok"] is False
    assert response["error_code"] == "timeout_unknown"
    assert response["external_effect_status"] == "timeout_unknown"
    assert response["definitely_no_external_effect"] is False
    assert "Sent folder" in response["error"]


def test_send_without_transport_outside_test_mode_is_refused() -> None:
    with pytest.raises(GmailExtensionError) as exc_info:
        send_gmail_message(None, BASE_INPUT, test_mode=False)

    assert exc_info.value.code == "internal_error"


def test_unknown_input_fields_are_rejected() -> None:
    response = handle_payload(
        _payload({**BASE_INPUT, "attachments": ["artifact"]}),
        transport_factory=lambda token: GmailTransport(token, opener=RecordingOpener()),
    )

    assert response["error_code"] == "invalid_payload"


# --- QA fixes: Unicode separators, surrogates, blank HTML, cross-field dedupe ---


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subject", "Hello\u2028Bcc: victim@example.com"),
        ("subject", "Hello\u2029X-Injected: 1"),
        ("subject", "Hello\u0085X-Injected: 1"),
        ("subject", "C1 control \u009b"),
        ("subject", "Lone surrogate \ud800"),
        ("to", ["Ann\u2028Lee <ann@example.com>"]),
        ("cc", ["Team\u0085 <team@example.com>"]),
        ("bcc", ["Arch\ud800 <archive@example.com>"]),
        ("reply_to", "Support\u2029 <support@example.com>"),
    ],
)
def test_unicode_line_separators_controls_and_surrogates_in_headers_are_invalid(
    field: str, value
) -> None:
    with pytest.raises(GmailExtensionError) as exc_info:
        build_raw_message({**BASE_INPUT, field: value})

    assert exc_info.value.code == "invalid_payload"
    assert "victim" not in exc_info.value.message


@pytest.mark.parametrize("test_mode", [True, False])
def test_unicode_separator_in_subject_is_invalid_payload_not_internal_error(
    test_mode: bool,
) -> None:
    opener = RecordingOpener()
    response = handle_payload(
        _payload({**BASE_INPUT, "subject": "Order\u2028received"}, test_mode=test_mode),
        transport_factory=lambda token: GmailTransport(token, opener=opener),
    )

    assert response["ok"] is False
    assert response["error_code"] == "invalid_payload"
    assert opener.requests == []


@pytest.mark.parametrize("field", ["text_body", "html_body"])
def test_lone_surrogate_in_body_is_invalid_payload(field: str) -> None:
    surrogate = json.loads('"Thanks \\ud800 for your order"')
    for test_mode in (True, False):
        opener = RecordingOpener()
        response = handle_payload(
            _payload({**BASE_INPUT, field: surrogate}, test_mode=test_mode),
            transport_factory=lambda token, opener=opener: GmailTransport(token, opener=opener),
        )
        assert response["error_code"] == "invalid_payload"
        assert opener.requests == []


def test_assembly_value_error_becomes_invalid_payload(monkeypatch) -> None:
    from gmail import send

    def broken(*_args, **_kwargs):
        raise ValueError("header value appears to contain an embedded header")

    monkeypatch.setattr(send, "_assemble", broken)
    with pytest.raises(GmailExtensionError) as exc_info:
        build_raw_message(BASE_INPUT)
    assert exc_info.value.code == "invalid_payload"
    assert "embedded" not in exc_info.value.message


def test_assembly_unicode_error_becomes_invalid_payload(monkeypatch) -> None:
    from gmail import send

    def broken(*_args, **_kwargs):
        raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(send, "_assemble", broken)
    with pytest.raises(GmailExtensionError) as exc_info:
        build_raw_message(BASE_INPUT)
    assert exc_info.value.code == "invalid_payload"


@pytest.mark.parametrize("html_body", ["   ", "\n", "\r\n\t ", ""])
def test_blank_html_body_is_treated_as_absent(html_body: str) -> None:
    message = _decode(build_raw_message({**BASE_INPUT, "html_body": html_body}))

    assert message.get_content_type() == "text/plain"
    assert not message.is_multipart()


def test_recipients_are_deduplicated_across_fields_to_then_cc_then_bcc() -> None:
    message = _decode(
        build_raw_message(
            {
                **BASE_INPUT,
                "to": ["a@example.com"],
                "cc": ["A@EXAMPLE.com", "b@example.com"],
                "bcc": ["a@example.com", "B@example.com", "c@example.com"],
            }
        )
    )

    assert [address.addr_spec for address in message["To"].addresses] == ["a@example.com"]
    assert [address.addr_spec for address in message["Cc"].addresses] == ["b@example.com"]
    assert [address.addr_spec for address in message["Bcc"].addresses] == ["c@example.com"]


def test_cc_and_bcc_emptied_by_dedupe_are_omitted() -> None:
    message = _decode(
        build_raw_message(
            {
                **BASE_INPUT,
                "to": ["a@example.com"],
                "cc": ["A@example.com"],
                "bcc": ["a@EXAMPLE.COM"],
            }
        )
    )

    assert [address.addr_spec for address in message["To"].addresses] == ["a@example.com"]
    assert message["Cc"] is None
    assert message["Bcc"] is None


def test_recipient_limit_counts_addresses_after_cross_field_dedupe() -> None:
    addresses = [f"user{index}@example.com" for index in range(MAX_RECIPIENTS)]
    # 300 listed recipients, 100 distinct: accepted.
    message = _decode(
        build_raw_message({**BASE_INPUT, "to": addresses, "cc": addresses, "bcc": addresses})
    )
    assert len(message["To"].addresses) == MAX_RECIPIENTS
    assert message["Cc"] is None

    with pytest.raises(GmailExtensionError) as exc_info:
        build_raw_message({**BASE_INPUT, "to": addresses, "cc": ["extra@example.com"]})
    assert exc_info.value.code == "invalid_payload"

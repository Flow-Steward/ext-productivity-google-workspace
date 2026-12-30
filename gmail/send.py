"""Compose and send one email through the Gmail API ``users.messages.send``."""

from __future__ import annotations

import base64
import unicodedata
from collections.abc import Callable, Mapping
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import getaddresses
from typing import TYPE_CHECKING, Any

from .errors import GmailExtensionError

if TYPE_CHECKING:
    from .transport import GmailTransport

MAX_RECIPIENTS = 100
MAX_ADDRESS_LENGTH = 320
MAX_SUBJECT_LENGTH = 500
MAX_TEXT_BODY_CHARS = 1024 * 1024
MAX_HTML_BODY_CHARS = 2 * 1024 * 1024
#: Gmail accepts larger messages, but this operation carries no attachments.
MAX_RAW_MESSAGE_BYTES = 5 * 1024 * 1024
#: Control characters (C0, DEL, C1 such as U+0085), line and paragraph separators
#: (U+2028, U+2029) and lone surrogates. Any of them in a header could start a new
#: header line in some reader, or makes the email unencodable.
_FORBIDDEN_HEADER_CATEGORIES = frozenset({"Cc", "Zl", "Zp", "Cs"})
SCOPE_MESSAGE = (
    "This Gmail connection is not allowed to send email. Reconnect it on the Gmail tab "
    "and allow Flow Steward to send email on your behalf."
)


def send_gmail_message(
    transport: GmailTransport | None,
    operation_input: Mapping[str, Any],
    *,
    test_mode: bool,
) -> dict[str, Any]:
    raw = build_raw_message(operation_input)
    if test_mode:
        return suppressed_send()
    if transport is None:
        raise GmailExtensionError("internal_error", "Gmail transport is unavailable")
    return deliver(lambda: transport.send_message(raw))


def suppressed_send() -> dict[str, Any]:
    return {
        "message_id": "",
        "thread_id": "",
        "external_effect_status": "suppressed",
        "definitely_no_external_effect": True,
    }


def deliver(send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one send request and report exactly what is known about its outcome."""

    try:
        response = send()
    except GmailExtensionError as exc:
        if exc.code == "authorization_required" and exc.http_status == 403:
            raise GmailExtensionError(
                "authorization_required",
                SCOPE_MESSAGE,
                failure_class="provider",
                retryable=False,
                definitely_no_external_effect=True,
                external_effect_status="failed",
                http_status=403,
            ) from exc
        if exc.http_status is None and exc.code in {"response_too_large", "provider_unavailable"}:
            # Gmail answered with success, then the answer was unreadable: the
            # message may already be on its way.
            raise _sent_without_readable_answer() from exc
        raise
    message_id = response.get("id")
    thread_id = response.get("threadId")
    if not _valid_id(message_id) or not _valid_id(thread_id):
        raise _sent_without_readable_answer()
    return {
        "message_id": message_id,
        "thread_id": thread_id,
        "external_effect_status": "succeeded",
        "definitely_no_external_effect": False,
    }


def build_raw_message(operation_input: Mapping[str, Any]) -> str:
    """Return the base64url RFC 2822 message Gmail expects in ``raw``."""

    to = _address_list(operation_input.get("to"), "to", required=True)
    cc = _address_list(operation_input.get("cc"), "cc", required=False)
    bcc = _address_list(operation_input.get("bcc"), "bcc", required=False)
    # One address receives one copy: to wins over cc, cc wins over bcc. The limit
    # counts the recipients left after this.
    to_keys = {address.addr_spec.lower() for address in to}
    cc = tuple(address for address in cc if address.addr_spec.lower() not in to_keys)
    cc_keys = to_keys | {address.addr_spec.lower() for address in cc}
    bcc = tuple(address for address in bcc if address.addr_spec.lower() not in cc_keys)
    if len(to) + len(cc) + len(bcc) > MAX_RECIPIENTS:
        raise GmailExtensionError(
            "invalid_payload", f"to, cc and bcc may contain at most {MAX_RECIPIENTS} addresses"
        )
    reply_to = operation_input.get("reply_to")
    reply_to_address = (
        None if reply_to is None or reply_to == "" else _address(reply_to, "reply_to")
    )
    subject = _header_text(operation_input.get("subject"), "subject", MAX_SUBJECT_LENGTH)
    text_body = _body(operation_input.get("text_body"), "text_body", MAX_TEXT_BODY_CHARS, True)
    html_body = _body(operation_input.get("html_body"), "html_body", MAX_HTML_BODY_CHARS, False)

    try:
        raw_bytes = _assemble(to, cc, bcc, reply_to_address, subject, text_body, html_body)
    except (UnicodeError, ValueError) as exc:
        raise GmailExtensionError(
            "invalid_payload", "The email could not be built from these values"
        ) from exc
    if len(raw_bytes) > MAX_RAW_MESSAGE_BYTES:
        raise GmailExtensionError("invalid_payload", "The email is larger than 5 MiB")
    return base64.urlsafe_b64encode(raw_bytes).decode("ascii")


def _assemble(
    to: tuple[Address, ...],
    cc: tuple[Address, ...],
    bcc: tuple[Address, ...],
    reply_to_address: Address | None,
    subject: str,
    text_body: str,
    html_body: str,
) -> bytes:
    message = EmailMessage(policy=policy.SMTP)
    message["To"] = to
    if cc:
        message["Cc"] = cc
    if bcc:
        # Gmail routes Bcc recipients from this header and removes it from delivered copies.
        message["Bcc"] = bcc
    if reply_to_address is not None:
        message["Reply-To"] = reply_to_address
    message["Subject"] = subject
    message.set_content(text_body, charset="utf-8")
    if html_body:
        message.add_alternative(html_body, subtype="html", charset="utf-8")
    return message.as_bytes()


def _address_list(value: Any, field: str, *, required: bool) -> tuple[Address, ...]:
    if value is None or (not required and value == []):
        if required:
            raise GmailExtensionError("invalid_payload", f"{field} is required")
        return ()
    if not isinstance(value, list):
        raise GmailExtensionError("invalid_payload", f"{field} must be an array of addresses")
    if required and not value:
        raise GmailExtensionError("invalid_payload", f"{field} must contain an address")
    if len(value) > MAX_RECIPIENTS:
        raise GmailExtensionError(
            "invalid_payload", f"{field} may contain at most {MAX_RECIPIENTS} addresses"
        )
    result: list[Address] = []
    seen: set[str] = set()
    for item in value:
        address = _address(item, field)
        key = address.addr_spec.lower()
        if key not in seen:
            seen.add(key)
            result.append(address)
    return tuple(result)


def _address(value: Any, field: str) -> Address:
    text = _header_text(value, field, MAX_ADDRESS_LENGTH)
    parsed = getaddresses([text])
    if len(parsed) != 1:
        raise GmailExtensionError("invalid_payload", f"{field} must list one address per item")
    display_name, addr_spec = parsed[0]
    # The parser quietly repairs some input (it drops spaces inside a domain, for
    # example); accept only text whose address part is exactly what was parsed.
    written = text[text.rindex("<") + 1 : -1] if text.endswith(">") and "<" in text else text
    if (
        not addr_spec
        or written.strip() != addr_spec
        or not addr_spec.isascii()
        or addr_spec.count("@") != 1
        or any(char.isspace() or char in '<>(),;:"[]\\' for char in addr_spec)
    ):
        raise GmailExtensionError("invalid_payload", f"{field} contains an invalid email address")
    local_part, domain = addr_spec.split("@")
    labels = domain.split(".")
    if not local_part or len(labels) < 2 or not all(labels):
        raise GmailExtensionError("invalid_payload", f"{field} contains an invalid email address")
    try:
        return Address(display_name=display_name, addr_spec=addr_spec)
    except (HeaderParseError, IndexError, ValueError) as exc:
        raise GmailExtensionError(
            "invalid_payload", f"{field} contains an invalid email address"
        ) from exc


def _header_text(value: Any, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise GmailExtensionError("invalid_payload", f"{field} must be text")
    # CR, LF, other control characters and Unicode line separators would let a value
    # start a new header; lone surrogates cannot be encoded at all.
    if any(unicodedata.category(char) in _FORBIDDEN_HEADER_CATEGORIES for char in value):
        raise GmailExtensionError(
            "invalid_payload", f"{field} must not contain line breaks or control characters"
        )
    text = value.strip()
    if not text:
        raise GmailExtensionError("invalid_payload", f"{field} is required")
    if len(text) > limit:
        raise GmailExtensionError("invalid_payload", f"{field} exceeds {limit} characters")
    return text


def _body(value: Any, field: str, limit: int, required: bool) -> str:
    if value is None or value == "":
        if required:
            raise GmailExtensionError("invalid_payload", f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise GmailExtensionError("invalid_payload", f"{field} must be text")
    if not value.strip():
        if required:
            raise GmailExtensionError("invalid_payload", f"{field} is required")
        # A blank HTML part would make mail clients show an empty email.
        return ""
    if len(value) > limit:
        raise GmailExtensionError("invalid_payload", f"{field} exceeds {limit} characters")
    if "\x00" in value:
        raise GmailExtensionError("invalid_payload", f"{field} must not contain NUL characters")
    if any(unicodedata.category(char) == "Cs" for char in value):
        raise GmailExtensionError(
            "invalid_payload", f"{field} contains an invalid character (lone surrogate)"
        )
    return value


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 512 and value.isprintable()


def _sent_without_readable_answer() -> GmailExtensionError:
    return GmailExtensionError(
        "timeout_unknown",
        "Gmail accepted the request but its answer could not be read; the email may have been "
        "sent. Check the Sent folder before retrying.",
        ambiguous=True,
        failure_class="provider",
        retryable=False,
        definitely_no_external_effect=False,
        external_effect_status="timeout_unknown",
    )

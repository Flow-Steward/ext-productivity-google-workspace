"""Move complete emails (``.eml``) between Gmail and workflow file artifacts."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from email.parser import BytesHeaderParser
from email.utils import getaddresses
from typing import TYPE_CHECKING, Any

from flowsteward_extension_sdk import (
    ArtifactAccessError,
    PinnedPeerError,
    find_artifact_descriptor,
    report_progress,
    stream_artifact_bytes,
    write_artifact_stream,
)

from .artifacts import (
    GRANT_CONTENT_TYPE,
    _iter_decoded_base64url,
    _output_grant_limit,
    _size_text,
)
from .errors import GmailExtensionError
from .messages import _internal_date
from .send import deliver, suppressed_send
from .transport import MAX_RECEIVED_RAW_BYTES, MAX_SEND_RAW_BYTES
from .validation import identifier, mapping

if TYPE_CHECKING:
    from .transport import GmailTransport

OUTPUT_BINDING_KEY = "gmail_original_email"
INPUT_BINDING_KEY = "gmail_email_to_send"
#: Header section of an email to send; far above any real one.
MAX_HEADER_BYTES = 1024 * 1024
_OUTPUT_UNAVAILABLE = "The approved artifact output is unavailable"
_INPUT_UNAVAILABLE = "The approved input artifact is unavailable"


def get_raw_message(
    transport: GmailTransport,
    root_payload: dict[str, Any],
    operation_input: Mapping[str, Any],
    *,
    artifact_writer: Callable[..., dict[str, Any]] = write_artifact_stream,
) -> dict[str, Any]:
    limit = min(MAX_RECEIVED_RAW_BYTES, _output_grant_limit(root_payload, OUTPUT_BINDING_KEY))
    message_id = identifier(operation_input.get("message_id"), "message_id")
    report_progress("Downloading the original email from Gmail")
    message = transport.raw_message(message_id)
    encoded = message.pop("raw", None)
    label_ids = message.get("labelIds") or []
    if (
        message.get("id") != message_id
        or not isinstance(message.get("threadId"), str)
        or not isinstance(label_ids, list)
        or any(not isinstance(label_id, str) for label_id in label_ids)
        or not isinstance(encoded, str)
        or not encoded
    ):
        raise GmailExtensionError("provider_unavailable", "Gmail returned an invalid email")
    internal_date = _internal_date(message.get("internalDate"))
    digest = hashlib.sha256()
    size = 0

    def counted() -> Iterator[bytes]:
        nonlocal size
        for chunk in _iter_decoded_base64url(encoded, limit, too_large_code="message_too_large"):
            digest.update(chunk)
            size += len(chunk)
            yield chunk

    try:
        written = artifact_writer(
            root_payload,
            counted(),
            binding_key=OUTPUT_BINDING_KEY,
            content_type=GRANT_CONTENT_TYPE,
        )
    except GmailExtensionError:
        raise
    except Exception as exc:
        raise GmailExtensionError("artifact_output_unavailable", _OUTPUT_UNAVAILABLE) from exc
    handle = written.get("artifact_handle") if isinstance(written, Mapping) else None
    if not isinstance(handle, str) or not handle:
        raise GmailExtensionError("artifact_output_unavailable", _OUTPUT_UNAVAILABLE)
    report_progress(f"Saved the original email ({_size_text(size)})")
    return {
        "email_artifact_handle": handle,
        "message_id": message_id,
        "thread_id": message["threadId"],
        "label_ids": list(label_ids),
        "history_id": str(message.get("historyId") or ""),
        "internal_date": internal_date,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }


def send_raw_message(
    transport: GmailTransport | None,
    root_payload: dict[str, Any],
    operation_input: Mapping[str, Any],
    *,
    test_mode: bool,
    artifact_streamer: Callable[..., Iterable[bytes]] = stream_artifact_bytes,
) -> dict[str, Any]:
    handle = identifier(operation_input.get("email_artifact_handle"), "email_artifact_handle")
    thread_id = operation_input.get("thread_id")
    # A blank mapped value means "no thread", like every other optional text field.
    thread = None if thread_id is None or thread_id == "" else identifier(thread_id, "thread_id")
    runtime = mapping(root_payload.get("runtime_context"))
    if test_mode and runtime.get("_host_test_mode_suppression") is True:
        # The host suppressed the step that would have produced the file.
        return suppressed_send()
    email_bytes = _input_email(root_payload, handle, artifact_streamer)
    _require_sendable(email_bytes)
    if test_mode:
        return suppressed_send()
    if transport is None:
        raise GmailExtensionError("internal_error", "Gmail transport is unavailable")
    report_progress(f"Sending the email ({_size_text(len(email_bytes))})")
    return deliver(lambda: transport.send_raw_message(email_bytes, thread))


def _input_email(
    payload: dict[str, Any], handle: str, streamer: Callable[..., Iterable[bytes]]
) -> bytes:
    try:
        descriptor = find_artifact_descriptor(
            payload, artifact_id=handle, binding_key=INPUT_BINDING_KEY, role="input"
        )
        access = mapping(descriptor.get("access"))
        size = descriptor.get("size_bytes")
        if (
            descriptor.get("role") != "input"
            or descriptor.get("binding_key") != INPUT_BINDING_KEY
            or access.get("transport") != "presigned_url"
            or access.get("mode") not in {"read", "read_write"}
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
        ):
            raise ArtifactAccessError("invalid input grant")
        if size > MAX_SEND_RAW_BYTES:
            raise _too_large()
        content = bytearray()
        for chunk in streamer(
            payload, artifact_id=handle, binding_key=INPUT_BINDING_KEY, timeout_seconds=30.0
        ):
            content.extend(chunk)
            if len(content) > size:
                break
        if len(content) != size:
            raise ArtifactAccessError("input artifact does not have its signed size")
    except GmailExtensionError:
        raise
    except (ArtifactAccessError, PinnedPeerError, OSError, TypeError, ValueError) as exc:
        raise GmailExtensionError("artifact_input_unavailable", _INPUT_UNAVAILABLE) from exc
    return bytes(content)


def _require_sendable(email_bytes: bytes) -> None:
    """Refuse a file that is not an email or names no recipient before Gmail sees it."""
    head = email_bytes[:MAX_HEADER_BYTES]
    ends = [index for index in (head.find(b"\r\n\r\n"), head.find(b"\n\n")) if index >= 0]
    if not ends and len(email_bytes) > MAX_HEADER_BYTES:
        raise GmailExtensionError("invalid_payload", "The file is not an email (.eml)")
    headers = BytesHeaderParser().parsebytes(head[: min(ends)] if ends else head)
    recipients = [
        str(value) for name in ("To", "Cc", "Bcc") for value in headers.get_all(name, failobj=[])
    ]
    if not any("@" in address for _name, address in getaddresses(recipients)):
        raise GmailExtensionError(
            "invalid_payload",
            "The file is not an email (.eml) with a recipient in its To, Cc or Bcc header",
        )


def _too_large() -> GmailExtensionError:
    return GmailExtensionError(
        "message_too_large",
        f"The email is larger than Gmail accepts ({MAX_SEND_RAW_BYTES // (1024 * 1024)} MiB "
        "including encoded attachments)",
    )

from __future__ import annotations

import base64
import codecs
import hashlib
import os
import re
from collections.abc import Callable, Mapping
from typing import Any

from flowsteward_extension_sdk import (
    ArtifactAccessError,
    find_artifact_descriptor,
    report_progress,
    write_artifact_stream,
)
from flowsteward_extension_sdk.http import verified_platform_grant_signature

from .errors import GmailExtensionError
from .messages import find_attachment_part
from .transport import MAX_ATTACHMENT_BYTES, GmailTransport

_TOKEN_ATTACHMENT_BIN = "attachment.bin"  # nosec B105 - a default file name, not a secret
_MESSAGE_THE_APPROVED_ARTIFACT_OUTPUT_IS_UNAVAILABLE = "The approved artifact output is unavailable"
_MESSAGE_ATTACHMENT_TYPE_IS_NOT_ALLOWED = "Attachment type is not allowed"

BINDING_KEY = "attachment_artifact_handle"
GRANT_CONTENT_TYPE = "application/octet-stream"
_ALLOWED_TYPES = {
    ".pdf": {"application/pdf"},
    ".csv": {"text/csv", "application/csv"},
    ".txt": {"text/plain"},
    ".xls": {
        "application/vnd.ms-excel",
        "application/msexcel",
        "application/x-msexcel",
    },
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".doc": {"application/msword"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ".ppt": {"application/vnd.ms-powerpoint"},
    ".pptx": {"application/vnd.openxmlformats-officedocument.presentationml.presentation"},
    ".jpg": {"image/jpeg", "image/jpg", "image/pjpeg"},
    ".jpeg": {"image/jpeg", "image/jpg", "image/pjpeg"},
    ".png": {"image/png", "image/x-png"},
    ".gif": {"image/gif"},
    ".webp": {"image/webp"},
    ".heic": {"image/heic", "image/heif"},
    ".heif": {"image/heic", "image/heif"},
    ".tif": {"image/tiff"},
    ".tiff": {"image/tiff"},
}
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    ".pdf": (b"%PDF-",),
    ".xls": (_OLE_MAGIC,),
    ".doc": (_OLE_MAGIC,),
    ".ppt": (_OLE_MAGIC,),
    ".xlsx": (_ZIP_MAGIC,),
    ".docx": (_ZIP_MAGIC,),
    ".pptx": (_ZIP_MAGIC,),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
}
_HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
_TEXT_SUFFIXES = frozenset({".csv", ".txt"})


def get_attachment(
    transport: GmailTransport,
    root_payload: dict[str, Any],
    operation_input: Mapping[str, Any],
    *,
    artifact_writer: Callable[..., dict[str, Any]] = write_artifact_stream,
) -> dict[str, Any]:
    grant_limit = _output_grant_limit(root_payload)
    message_id = _identifier(operation_input.get("message_id"), "message_id")
    attachment_id = _identifier(operation_input.get("attachment_id"), "attachment_id")
    report_progress("Reading the message")
    message = transport.message(message_id)
    part = find_attachment_part(message, attachment_id)
    raw_body = part.get("body")
    body = raw_body if isinstance(raw_body, Mapping) else {}
    effective_limit = min(MAX_ATTACHMENT_BYTES, grant_limit)
    declared_size = body.get("size")
    if declared_size is not None:
        if (
            isinstance(declared_size, bool)
            or not isinstance(declared_size, int)
            or declared_size < 0
        ):
            raise GmailExtensionError(
                "provider_unavailable", "Gmail returned an invalid attachment size"
            )
        if declared_size > effective_limit:
            raise GmailExtensionError("attachment_too_large", "The Gmail attachment is too large")
    filename = _safe_filename(str(part.get("filename") or _TOKEN_ATTACHMENT_BIN))
    encoded = body.get("data")
    if not encoded:
        provider_attachment_id = str(body.get("attachmentId") or "")
        if not provider_attachment_id:
            raise GmailExtensionError("attachment_not_found", "The Gmail attachment was not found")
        report_progress(f"Downloading {filename} from Gmail")
        encoded = transport.attachment(message_id, provider_attachment_id).get("data")
    encoded_text = str(encoded or "")
    content_type = str(part.get("mimeType") or "application/octet-stream").lower()
    digest, decoded_size = _validate_decoded_stream(
        filename,
        content_type,
        encoded_text,
        effective_limit,
    )
    report_progress(f"Saving {filename} ({_size_text(decoded_size)})")
    try:
        written = artifact_writer(
            root_payload,
            _iter_decoded_base64url(encoded_text, effective_limit),
            binding_key=BINDING_KEY,
            content_type=GRANT_CONTENT_TYPE,
        )
    except Exception as exc:
        raise GmailExtensionError(
            "artifact_output_unavailable", _MESSAGE_THE_APPROVED_ARTIFACT_OUTPUT_IS_UNAVAILABLE
        ) from exc
    handle = written.get("artifact_handle") if isinstance(written, Mapping) else None
    if not isinstance(handle, str) or not handle:
        raise GmailExtensionError(
            "artifact_output_unavailable", _MESSAGE_THE_APPROVED_ARTIFACT_OUTPUT_IS_UNAVAILABLE
        )
    return {
        "attachment_artifact_handle": handle,
        "attachment_metadata": {
            "message_id": message_id,
            "attachment_id": attachment_id,
            "original_filename": filename,
            "content_type": content_type,
            "size_bytes": decoded_size,
            "sha256": digest,
        },
    }


def _output_grant_limit(payload: dict[str, Any], binding_key: str = BINDING_KEY) -> int:
    try:
        descriptor = find_artifact_descriptor(payload, binding_key=binding_key, role="output")
        access = descriptor.get("access")
        if not isinstance(access, dict):
            raise ArtifactAccessError("missing access")
        max_size = access.get("max_size_bytes")
        if (
            descriptor.get("role") != "output"
            or descriptor.get("binding_key") != binding_key
            or descriptor.get("content_type") != GRANT_CONTENT_TYPE
            or access.get("transport") != "presigned_url"
            or access.get("mode") not in {"write", "read_write"}
            or not isinstance(max_size, int)
            or isinstance(max_size, bool)
            or max_size <= 0
            or not verified_platform_grant_signature(descriptor, access)
        ):
            raise ArtifactAccessError("invalid grant")
        return max_size
    except (ArtifactAccessError, TypeError, ValueError) as exc:
        raise GmailExtensionError(
            "artifact_output_unavailable", _MESSAGE_THE_APPROVED_ARTIFACT_OUTPUT_IS_UNAVAILABLE
        ) from exc


def _identifier(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 512 or any(ord(char) < 32 for char in text):
        raise GmailExtensionError("invalid_payload", f"{field} is invalid")
    return text


def _size_text(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{max(1, round(size_bytes / 1024))} KB"


def _safe_filename(value: str) -> str:
    name = os.path.basename(value.replace("\\", "/"))
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    if not name:
        name = _TOKEN_ATTACHMENT_BIN
    encoded = name.encode("utf-8")[:240]
    return encoded.decode("utf-8", errors="ignore") or _TOKEN_ATTACHMENT_BIN


def _validate_decoded_stream(
    filename: str,
    content_type: str,
    encoded: str,
    max_bytes: int,
) -> tuple[str, int]:
    suffix = next((item for item in _ALLOWED_TYPES if filename.lower().endswith(item)), "")
    # Many mail programs label every attachment application/octet-stream. That is accepted
    # where the file's own first bytes prove its type, which plain text has none of.
    if not suffix or (
        content_type not in _ALLOWED_TYPES[suffix]
        and (content_type != GRANT_CONTENT_TYPE or suffix in _TEXT_SUFFIXES)
    ):
        raise GmailExtensionError(
            "attachment_type_disallowed", _MESSAGE_ATTACHMENT_TYPE_IS_NOT_ALLOWED
        )
    digest = hashlib.sha256()
    decoded_size = 0
    prefix = bytearray()
    text_decoder = codecs.getincrementaldecoder("utf-8")() if suffix in _TEXT_SUFFIXES else None
    try:
        for chunk in _iter_decoded_base64url(encoded, max_bytes):
            digest.update(chunk)
            decoded_size += len(chunk)
            if len(prefix) < 16:
                prefix.extend(chunk[: 16 - len(prefix)])
            if text_decoder is not None:
                if b"\x00" in chunk:
                    raise UnicodeDecodeError("utf-8", chunk, 0, 1, "NUL is not text")
                text_decoder.decode(chunk, final=False)
        if text_decoder is not None:
            text_decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        raise GmailExtensionError(
            "attachment_type_disallowed", _MESSAGE_ATTACHMENT_TYPE_IS_NOT_ALLOWED
        ) from exc
    if not _has_signature(suffix, bytes(prefix)):
        raise GmailExtensionError(
            "attachment_type_disallowed", _MESSAGE_ATTACHMENT_TYPE_IS_NOT_ALLOWED
        )
    return digest.hexdigest(), decoded_size


def _has_signature(suffix: str, prefix: bytes) -> bool:
    if suffix in _TEXT_SUFFIXES:
        return True
    if suffix == ".webp":
        return prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP"
    if suffix in {".heic", ".heif"}:
        return prefix[4:8] == b"ftyp" and prefix[8:12] in _HEIF_BRANDS
    return prefix.startswith(_SIGNATURES[suffix])


def _iter_decoded_base64url(
    encoded: str, max_bytes: int, *, too_large_code: str = "attachment_too_large"
):
    text = str(encoded or "")
    chunk_chars = 64 * 1024
    decoded_size = 0
    try:
        for offset in range(0, len(text), chunk_chars):
            block = text[offset : offset + chunk_chars]
            if offset + chunk_chars >= len(text):
                block += "=" * (-len(block) % 4)
            decoded = base64.b64decode(
                block.replace("-", "+").replace("_", "/"),
                validate=True,
            )
            decoded_size += len(decoded)
            if decoded_size > max_bytes:
                raise GmailExtensionError(too_large_code, "The Gmail content is too large")
            if decoded:
                yield decoded
    except ValueError as exc:
        raise GmailExtensionError(
            "provider_unavailable", "Gmail returned invalid base64 data"
        ) from exc

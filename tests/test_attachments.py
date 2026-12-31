from __future__ import annotations

import base64

import pytest
from gmail import artifacts
from gmail.errors import GmailExtensionError


def _encoded(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


class AttachmentTransport:
    def __init__(self, data: bytes, declared_size: int | None = None) -> None:
        body: dict[str, object] = {"data": _encoded(data)}
        if declared_size is not None:
            body["size"] = declared_size
        self.payload = {
            "payload": {
                "parts": [
                    {
                        "partId": "part-1",
                        "filename": "report.pdf",
                        "mimeType": "application/pdf",
                        "body": body,
                    }
                ]
            }
        }

    def message(self, _message_id):
        return self.payload


class ProviderAttachmentTransport(AttachmentTransport):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.payload["payload"]["parts"][0]["body"] = {
            "attachmentId": "private-provider-id",
            "size": len(data),
        }
        self.encoded = _encoded(data)

    def attachment(self, message_id, provider_attachment_id):
        assert message_id == "m1"
        assert provider_attachment_id == "private-provider-id"
        return {"data": self.encoded}


def test_attachment_writes_bytes_only_to_artifact_and_returns_handle(monkeypatch) -> None:
    written: list[bytes] = []
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)

    result = artifacts.get_attachment(
        AttachmentTransport(b"%PDF-example"),  # type: ignore[arg-type]
        {},
        {"message_id": "m1", "attachment_id": "part-1"},
        artifact_writer=lambda _root, chunks, **_kwargs: (
            written.append(b"".join(chunks)) or {"artifact_handle": "artifact:one"}  # type: ignore[func-returns-value]
        ),
    )

    assert written == [b"%PDF-example"]
    assert result["attachment_artifact_handle"] == "artifact:one"
    assert "data" not in result
    assert "base64" not in repr(result).lower()


def test_provider_attachment_id_is_internal_and_public_part_id_is_preserved(monkeypatch) -> None:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)

    result = artifacts.get_attachment(
        ProviderAttachmentTransport(b"%PDF-example"),  # type: ignore[arg-type]
        {},
        {"message_id": "m1", "attachment_id": "part-1"},
        artifact_writer=lambda _root, chunks, **_kwargs: (  # type: ignore[arg-type]
            b"".join(chunks) and {"artifact_handle": "artifact:one"}
        ),
    )

    assert result["attachment_metadata"]["attachment_id"] == "part-1"
    assert "private-provider-id" not in repr(result)


def test_legacy_xls_accepts_generic_imap_compatible_mime(monkeypatch) -> None:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)
    transport = AttachmentTransport(artifacts._OLE_MAGIC + b"legacy-workbook")
    part = transport.payload["payload"]["parts"][0]
    part["filename"] = "stock-feed.xls"
    part["mimeType"] = "application/x-msexcel"

    result = artifacts.get_attachment(
        transport,  # type: ignore[arg-type]
        {},
        {"message_id": "m1", "attachment_id": "part-1"},
        artifact_writer=lambda _root, chunks, **_kwargs: (  # type: ignore[arg-type]
            b"".join(chunks) and {"artifact_handle": "artifact:xls"}
        ),
    )

    assert result["attachment_artifact_handle"] == "artifact:xls"
    assert result["attachment_metadata"]["content_type"] == "application/x-msexcel"


def test_declared_size_is_early_rejection_but_decoded_size_is_authoritative(
    monkeypatch,
) -> None:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 8)
    _raises_input_110_1 = AttachmentTransport(b"%PDF-x", declared_size=9)
    with pytest.raises(GmailExtensionError) as declared_error:
        artifacts.get_attachment(
            _raises_input_110_1,  # type: ignore[arg-type]
            {},
            {"message_id": "m1", "attachment_id": "part-1"},
        )
    assert declared_error.value.code == "attachment_too_large"

    _raises_input_118_1 = AttachmentTransport(b"%PDF-actual-too-large", declared_size=1)
    with pytest.raises(GmailExtensionError) as actual_error:
        artifacts.get_attachment(
            _raises_input_118_1,  # type: ignore[arg-type]
            {},
            {"message_id": "m1", "attachment_id": "part-1"},
        )
    assert actual_error.value.code == "attachment_too_large"


@pytest.mark.parametrize("declared_size", [True, False, -1, "12"])
def test_attachment_rejects_malformed_declared_provider_size(
    monkeypatch,
    declared_size,
) -> None:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)

    _raises_input_134_1 = AttachmentTransport(b"%PDF-example", declared_size=declared_size)
    with pytest.raises(GmailExtensionError) as error:
        artifacts.get_attachment(
            _raises_input_134_1,  # type: ignore[arg-type]
            {},
            {"message_id": "m1", "attachment_id": "part-1"},
        )

    assert error.value.code == "provider_unavailable"


def test_attachment_reports_each_stage_before_it_runs(monkeypatch) -> None:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)
    stages: list[str] = []
    monkeypatch.setattr(
        artifacts, "report_progress", lambda message="", **_kw: stages.append(message)
    )

    artifacts.get_attachment(
        ProviderAttachmentTransport(b"%PDF-example"),  # type: ignore[arg-type]
        {},
        {"message_id": "m1", "attachment_id": "part-1"},
        artifact_writer=lambda _root, chunks, **_kwargs: (  # type: ignore[arg-type]
            b"".join(chunks) and {"artifact_handle": "artifact:one"}
        ),
    )

    assert stages == [
        "Reading the message",
        "Downloading report.pdf from Gmail",
        "Saving report.pdf (1 KB)",
    ]


JPEG = b"\xff\xd8\xff\xe0photo-bytes"
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00"
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


def _download(monkeypatch, filename: str, mime_type: str, data: bytes) -> dict:
    monkeypatch.setattr(artifacts, "_output_grant_limit", lambda _payload: 1024)
    transport = AttachmentTransport(data)
    transport.payload["payload"]["parts"][0].update(filename=filename, mimeType=mime_type)
    return artifacts.get_attachment(
        transport,  # type: ignore[arg-type]
        {},
        {"message_id": "m1", "attachment_id": "part-1"},
        artifact_writer=lambda _root, chunks, **_kwargs: (  # type: ignore[arg-type]
            b"".join(chunks) and {"artifact_handle": "artifact:one"}
        ),
    )


@pytest.mark.parametrize(
    ("filename", "mime_type", "data"),
    [
        ("IMG_1.JPG", "image/jpeg", JPEG),
        ("IMG_2.heic", "image/heic", HEIC),
        ("shot.webp", "image/webp", WEBP),
        ("shot.png", "image/png", b"\x89PNG\r\n\x1a\nrest"),
        ("old.doc", "application/msword", artifacts._OLE_MAGIC),
        (
            "letter.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            b"PK\x03\x04rest",
        ),
        ("letter.docx", "application/octet-stream", b"PK\x03\x04rest"),
        ("scan.pdf", "application/octet-stream", b"%PDF-1.7"),
    ],
)
def test_photos_and_word_files_are_downloadable(monkeypatch, filename, mime_type, data) -> None:
    result = _download(monkeypatch, filename, mime_type, data)
    assert result["attachment_metadata"]["original_filename"] == filename


@pytest.mark.parametrize(
    ("filename", "mime_type", "data"),
    [
        ("photo.jpg", "image/jpeg", b"MZ-program"),
        ("photo.jpg", "application/pdf", JPEG),
        ("photo.heic", "image/heic", b"\x00\x00\x00\x18ftypqt  "),
        ("notes.txt", "application/octet-stream", b"text"),
        ("setup.exe", "application/octet-stream", b"MZ"),
    ],
)
def test_content_that_does_not_match_its_type_is_refused(
    monkeypatch, filename, mime_type, data
) -> None:
    with pytest.raises(GmailExtensionError) as error:
        _download(monkeypatch, filename, mime_type, data)
    assert error.value.code == "attachment_type_disallowed"

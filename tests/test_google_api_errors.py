from __future__ import annotations

import io
import json
from urllib.error import HTTPError

import pytest

API_KEY = "AIzaSyDUMMY-key-value_1234567890"
ACCESS_TOKEN = "ya29.a0DummyAccessToken-value"


def _body(status: str, message: str) -> bytes:
    return json.dumps(
        {"error": {"code": 403, "status": status, "message": message, "errors": []}}
    ).encode()


@pytest.mark.parametrize(
    ("module_name", "service"),
    [("sheets.transport", "Google Sheets"), ("drive.transport", "Google Drive")],
)
def test_google_403_reports_status_message_and_picker_hint(module_name, service) -> None:
    import importlib

    transport = importlib.import_module(module_name)

    error = transport._http_error(
        403, _body("PERMISSION_DENIED", "The caller does not have permission")
    )

    assert error.message == (
        f"{service} rejected the request: 403 PERMISSION_DENIED: "
        "The caller does not have permission. With the drive.file scope the file "
        "must be granted to this connection through Google Picker"
    )


def test_google_404_adds_the_picker_hint() -> None:
    from sheets.transport import _http_error

    error = _http_error(404, _body("NOT_FOUND", "Requested entity was not found."))

    assert error.code == "google_file_not_found"
    assert error.message == (
        "Google Sheets rejected the request: 404 NOT_FOUND: Requested entity was not found.. "
        "With the drive.file scope the file must be granted to this connection through "
        "Google Picker"
    )


def test_google_error_without_json_body_still_reports_status() -> None:
    from drive.transport import _http_error

    error = _http_error(500, b"<html>backend error</html>")

    assert error.code == "provider_unavailable"
    assert error.message == "Google Drive rejected the request: 500"


def test_google_error_message_never_echoes_keys_tokens_or_urls() -> None:
    from sheets.transport import _http_error

    message = (
        f"API key {API_KEY} not valid for https://sheets.googleapis.com/v4/x?key={API_KEY} "
        f"Authorization: Bearer {ACCESS_TOKEN} access_token={ACCESS_TOKEN}"
    )
    error = _http_error(400, _body("INVALID_ARGUMENT", message))

    assert error.message.startswith("Google Sheets rejected the request: 400 INVALID_ARGUMENT: ")
    assert API_KEY not in error.message
    assert ACCESS_TOKEN not in error.message
    assert "googleapis.com" not in error.message
    assert "Bearer" not in error.message


def test_google_error_message_is_length_capped_and_status_is_validated() -> None:
    from google_api_errors import MESSAGE_LIMIT, google_error_message

    message = google_error_message("Google Sheets", 400, _body("not a status; DROP", "x" * 5000))

    detail = message.removeprefix("Google Sheets rejected the request: 400: ")
    assert len(detail) == MESSAGE_LIMIT
    assert detail.endswith("...")
    assert "DROP" not in message


def test_sheets_transport_raises_the_google_diagnosis_without_the_token_or_url() -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.transport import SheetsTransport

    def opener(request, **_kwargs):
        raise HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(_body("PERMISSION_DENIED", "The caller does not have permission")),
        )

    transport = SheetsTransport(
        ACCESS_TOKEN, opener=opener, sleep=lambda _seconds: None, jitter=lambda: 0.0
    )
    with pytest.raises(SheetsExtensionError) as exc_info:
        transport.values_get("spreadsheet-1", "'Data'!A1")

    error = exc_info.value
    assert error.http_status == 403
    assert error.message.startswith(
        "Google Sheets rejected the request: 403 PERMISSION_DENIED: "
        "The caller does not have permission. With the drive.file scope"
    )
    assert ACCESS_TOKEN not in str(error)
    assert "spreadsheet-1" not in error.message

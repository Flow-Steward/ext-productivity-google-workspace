from __future__ import annotations

import io
import json
from urllib.error import HTTPError

import pytest
from conftest import HOST_CONTRACT_VERSION, ROOT_STEP_SCOPE

METADATA = {
    "sheets": [
        {
            "properties": {
                "sheetId": 123,
                "title": "Orders",
                "gridProperties": {"rowCount": 100, "columnCount": 17},
            }
        }
    ]
}


def _input(**overrides):
    value = {
        "connection_ref": "google-a",
        "spreadsheet_id": "spreadsheet-1",
        "sheet_id": 123,
        "range": "20:20",
        "background_color": "#F4CCCC",
    }
    value.update(overrides)
    return {key: item for key, item in value.items() if item is not None}


class FormatTransport:
    def __init__(self) -> None:
        self.batches: list = []
        self.metadata = METADATA

    def spreadsheet_metadata(self, _spreadsheet_id):
        return self.metadata

    def batch_update(self, spreadsheet_id, requests):
        self.batches.append((spreadsheet_id, requests))
        return {}


def _payload(operation_input, *, test_mode=False, secrets=True):
    connection = {
        "connection_id": "google-a",
        "connection_type_id": "google_sheets_account",
        "secrets": {"access_token": "token-a"} if secrets else {},
    }
    return {
        "contract_version": HOST_CONTRACT_VERSION,
        "mode": "action",
        "runtime_context": {
            **ROOT_STEP_SCOPE,
            "test_mode": test_mode,
            "external_effect_id": "effect-123",
        },
        "action": {
            "action_id": "format_google_sheet_range",
            "page_id": "workflow-builder",
            "component_id": "workflow-test-run",
            "context": {"workflow_id": "release-audit-workflow"},
            "input": operation_input,
            "target": {"connection": connection},
        },
    }


# --- range parsing ---------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "normalized", "grid"),
    [
        (
            "A20:Q20",
            "A20:Q20",
            {
                "sheetId": 7,
                "startRowIndex": 19,
                "endRowIndex": 20,
                "startColumnIndex": 0,
                "endColumnIndex": 17,
            },
        ),
        (
            "b3",
            "B3",
            {
                "sheetId": 7,
                "startRowIndex": 2,
                "endRowIndex": 3,
                "startColumnIndex": 1,
                "endColumnIndex": 2,
            },
        ),
        ("20:20", "20:20", {"sheetId": 7, "startRowIndex": 19, "endRowIndex": 20}),
        ("2:5", "2:5", {"sheetId": 7, "startRowIndex": 1, "endRowIndex": 5}),
        ("a:c", "A:C", {"sheetId": 7, "startColumnIndex": 0, "endColumnIndex": 3}),
        ("AA:AA", "AA:AA", {"sheetId": 7, "startColumnIndex": 26, "endColumnIndex": 27}),
        (
            "A2:Q",
            "A2:Q",
            {"sheetId": 7, "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 17},
        ),
        (
            " C5:C5 ",
            "C5:C5",
            {
                "sheetId": 7,
                "startRowIndex": 4,
                "endRowIndex": 5,
                "startColumnIndex": 2,
                "endColumnIndex": 3,
            },
        ),
    ],
)
def test_range_parses_cells_columns_rows_and_open_ranges(value, normalized, grid) -> None:
    from sheets.formatting import parse_format_range

    parsed = parse_format_range(value)

    assert parsed.normalized == normalized
    assert parsed.grid_range(7) == grid


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        None,
        20,
        "Sheet1!A1:B2",
        "'Orders'!20:20",
        "$A$1:$B$2",
        "A1:B2:C3",
        "A1 :B2",
        "A0",
        "0:0",
        "20",
        "A",
        "B2:A2",
        "A3:A2",
        "C:A",
        "5:2",
        "A:B5",
        "5:B",
        "2:A5",
        "A1:5",
        "ABCD1",
        "A12345678",
        "A1:",
        ":A1",
        "A1\n",
        "R1C1",
        "A1:B2\x00",
    ],
)
def test_range_rejects_sheet_qualified_and_malformed_input(value) -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import parse_format_range

    with pytest.raises(SheetsExtensionError) as exc_info:
        parse_format_range(value)
    assert exc_info.value.code == "invalid_payload"


# --- colour parsing --------------------------------------------------------


def test_hex_colour_converts_to_unit_float_channels() -> None:
    from sheets.formatting import parse_hex_color

    assert parse_hex_color("#F4CCCC", "background_color") == {
        "red": 244 / 255,
        "green": 204 / 255,
        "blue": 204 / 255,
    }
    assert parse_hex_color("#000000", "x") == {"red": 0.0, "green": 0.0, "blue": 0.0}
    assert parse_hex_color("#ffffff", "x") == {"red": 1.0, "green": 1.0, "blue": 1.0}


@pytest.mark.parametrize(
    "value", ["F4CCCC", "#F4CCC", "#F4CCCCC", "#GGGGGG", "red", "#F4CCCC80", "", None, 0xF4CCCC]
)
def test_hex_colour_rejects_anything_but_rrggbb(value) -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import parse_hex_color

    with pytest.raises(SheetsExtensionError) as exc_info:
        parse_hex_color(value, "background_color")
    assert exc_info.value.code == "invalid_payload"
    assert "background_color" in exc_info.value.message


# --- input contract --------------------------------------------------------


def test_input_normalizes_range_and_colours() -> None:
    from sheets.formatting import validated_format_input

    assert validated_format_input(
        _input(range="a20:q20", background_color="#f4cccc", text_color="#990000", bold=True)
    ) == {
        "connection_ref": "google-a",
        "spreadsheet_id": "spreadsheet-1",
        "sheet_id": 123,
        "range": "A20:Q20",
        "background_color": "#F4CCCC",
        "text_color": "#990000",
        "bold": True,
    }


@pytest.mark.parametrize(
    "value",
    [
        _input(background_color=None),
        _input(background_color=None, clear_format=False),
        _input(extra="forbidden"),
        _input(sheet_title="Orders"),
        _input(sheet_id=None),
        _input(sheet_id=-1),
        _input(sheet_id=True),
        _input(spreadsheet_id=None),
        _input(spreadsheet_id="https://docs.google.com/spreadsheets/d/x"),
        _input(connection_ref=None),
        _input(range=None),
        _input(range="Orders!20:20"),
        _input(bold="yes"),
        _input(clear_format=1),
        _input(text_color="#12345"),
        "not-a-mapping",
    ],
)
def test_input_contract_is_closed_and_needs_one_formatting_input(value) -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import validated_format_input

    with pytest.raises(SheetsExtensionError) as exc_info:
        validated_format_input(value)
    assert exc_info.value.code == "invalid_payload"


def test_bold_false_alone_is_a_formatting_input() -> None:
    from sheets.formatting import validated_format_input

    assert validated_format_input(_input(background_color=None, bold=False))["bold"] is False


# --- request body and field mask ---------------------------------------------


def test_background_only_masks_only_background_colour() -> None:
    from sheets.formatting import format_google_sheet_range

    transport = FormatTransport()
    result = format_google_sheet_range(transport, {}, _input())

    assert result == {"spreadsheet_id": "spreadsheet-1", "sheet_id": 123, "range": "20:20"}
    assert transport.batches == [
        (
            "spreadsheet-1",
            [
                {
                    "repeatCell": {
                        "range": {"sheetId": 123, "startRowIndex": 19, "endRowIndex": 20},
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": {
                                    "red": 244 / 255,
                                    "green": 204 / 255,
                                    "blue": 204 / 255,
                                },
                                "backgroundColorStyle": {
                                    "rgbColor": {
                                        "red": 244 / 255,
                                        "green": 204 / 255,
                                        "blue": 204 / 255,
                                    }
                                },
                            }
                        },
                        "fields": (
                            "userEnteredFormat.backgroundColor,"
                            "userEnteredFormat.backgroundColorStyle"
                        ),
                    }
                }
            ],
        )
    ]


def test_text_colour_and_bold_mask_only_their_text_format_fields() -> None:
    from sheets.formatting import repeat_cell_request

    request = repeat_cell_request({"range": "A20:Q20", "text_color": "#990000", "bold": False}, 123)

    assert request == {
        "repeatCell": {
            "range": {
                "sheetId": 123,
                "startRowIndex": 19,
                "endRowIndex": 20,
                "startColumnIndex": 0,
                "endColumnIndex": 17,
            },
            "cell": {
                "userEnteredFormat": {
                    "textFormat": {
                        "foregroundColor": {"red": 153 / 255, "green": 0.0, "blue": 0.0},
                        "foregroundColorStyle": {
                            "rgbColor": {"red": 153 / 255, "green": 0.0, "blue": 0.0}
                        },
                        "bold": False,
                    }
                }
            },
            "fields": (
                "userEnteredFormat.textFormat.foregroundColor,"
                "userEnteredFormat.textFormat.foregroundColorStyle,"
                "userEnteredFormat.textFormat.bold"
            ),
        }
    }


def test_all_three_properties_are_listed_in_the_mask() -> None:
    from sheets.formatting import repeat_cell_request

    request = repeat_cell_request(
        {"range": "B3", "background_color": "#FFFFFF", "text_color": "#000000", "bold": True},
        0,
    )

    assert request["repeatCell"]["fields"] == (
        "userEnteredFormat.backgroundColor,"
        "userEnteredFormat.backgroundColorStyle,"
        "userEnteredFormat.textFormat.foregroundColor,"
        "userEnteredFormat.textFormat.foregroundColorStyle,"
        "userEnteredFormat.textFormat.bold"
    )
    assert request["repeatCell"]["range"]["sheetId"] == 0


def test_clear_format_alone_resets_user_entered_format() -> None:
    from sheets.formatting import repeat_cell_request

    request = repeat_cell_request({"range": "A:C", "clear_format": True}, 123)

    assert request == {
        "repeatCell": {
            "range": {"sheetId": 123, "startColumnIndex": 0, "endColumnIndex": 3},
            "cell": {"userEnteredFormat": {}},
            "fields": "userEnteredFormat",
        }
    }


def test_clear_format_with_colour_resets_then_applies_the_colour() -> None:
    from sheets.formatting import repeat_cell_request

    request = repeat_cell_request(
        {"range": "20:20", "clear_format": True, "background_color": "#F4CCCC"}, 123
    )

    assert request["repeatCell"]["fields"] == "userEnteredFormat"
    assert set(request["repeatCell"]["cell"]["userEnteredFormat"]) == {
        "backgroundColor",
        "backgroundColorStyle",
    }


def test_sheet_title_selector_resolves_the_numeric_sheet_id() -> None:
    from sheets.formatting import format_google_sheet_range

    transport = FormatTransport()
    result = format_google_sheet_range(
        transport, {}, _input(sheet_id=None, sheet_title="Orders", range="A2:Q")
    )

    assert result == {"spreadsheet_id": "spreadsheet-1", "sheet_id": 123, "range": "A2:Q"}
    assert transport.batches[0][1][0]["repeatCell"]["range"] == {
        "sheetId": 123,
        "startRowIndex": 1,
        "startColumnIndex": 0,
        "endColumnIndex": 17,
    }


@pytest.mark.parametrize("value", ["101:101", "A101", "R1", "A1:R1", "A:R", "A101:B"])
def test_range_beyond_sheet_grid_is_refused_before_any_mutation(value) -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import format_google_sheet_range

    transport = FormatTransport()
    with pytest.raises(SheetsExtensionError) as exc_info:
        format_google_sheet_range(transport, {}, _input(range=value))
    assert exc_info.value.code == "invalid_payload"
    assert transport.batches == []


def test_unknown_sheet_id_is_google_sheet_not_found_without_mutation() -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import format_google_sheet_range

    transport = FormatTransport()
    with pytest.raises(SheetsExtensionError) as exc_info:
        format_google_sheet_range(transport, {}, _input(sheet_id=999))
    assert exc_info.value.code == "google_sheet_not_found"
    assert transport.batches == []


# --- runtime: dispatch, test mode, success envelope -------------------------


def test_dispatcher_routes_format_to_the_sheets_service() -> None:
    from dispatcher import OPERATION_REGISTRY

    assert OPERATION_REGISTRY["format_google_sheet_range"] == "sheets"


def test_test_mode_suppresses_before_oauth_or_provider(monkeypatch) -> None:
    from sheets import operations

    monkeypatch.setattr(
        operations,
        "access_token",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no OAuth")),
    )
    monkeypatch.setattr(
        operations,
        "SheetsTransport",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no provider")),
    )

    response = operations.handle_runtime(_payload(_input(), test_mode=True))

    assert response["ok"] is True
    assert response["external_effect_status"] == "suppressed"
    assert response["definitely_no_external_effect"] is True
    assert response["result"]["test_mode_status"] == "suppressed"


def test_test_mode_still_rejects_invalid_input(monkeypatch) -> None:
    from sheets import operations

    response = operations.handle_runtime(_payload(_input(range="Orders!20:20"), test_mode=True))

    assert response["ok"] is False
    assert response["error_code"] == "invalid_payload"


def test_runtime_success_reports_succeeded_external_effect(monkeypatch) -> None:
    from sheets import operations

    transport = FormatTransport()
    tokens: list = []

    def make_transport(token):
        tokens.append(token)
        return transport

    monkeypatch.setattr(operations, "SheetsTransport", make_transport)

    response = operations.handle_runtime(_payload(_input()))

    assert response["ok"] is True
    assert response["external_effect_status"] == "succeeded"
    assert response["result"] == {
        "spreadsheet_id": "spreadsheet-1",
        "sheet_id": 123,
        "range": "20:20",
    }
    assert tokens == ["token-a"]
    assert len(transport.batches) == 1


# --- error mapping through the real transport -------------------------------


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _google_error(status: int, reason: str = "", google_status: str = "") -> bytes:
    error: dict = {"code": status, "message": "private-canary"}
    if reason:
        error["errors"] = [{"reason": reason}]
    if google_status:
        error["status"] = google_status
    return json.dumps({"error": error}).encode()


def _run_with_opener(monkeypatch, opener):
    from sheets import operations
    from sheets.transport import SheetsTransport

    monkeypatch.setattr(
        operations, "SheetsTransport", lambda token: SheetsTransport(token, opener=opener)
    )
    return operations.handle_runtime(_payload(_input()))


def _metadata_then(error: HTTPError | None):
    calls: list = []

    def opener(request, **_kwargs):
        calls.append(request)
        if request.get_method() == "GET":
            return _Response(json.dumps(METADATA).encode())
        if error is not None:
            raise error
        return _Response(b'{"spreadsheetId":"spreadsheet-1","replies":[{}]}')

    return opener, calls


def test_transport_sends_one_batch_update_to_the_fixed_path(monkeypatch) -> None:
    opener, calls = _metadata_then(None)

    response = _run_with_opener(monkeypatch, opener)

    assert response["ok"] is True
    assert [request.get_method() for request in calls] == ["GET", "POST"]
    assert calls[1].full_url == (
        "https://sheets.googleapis.com/v4/spreadsheets/spreadsheet-1:batchUpdate"
    )
    body = json.loads(calls[1].data)
    assert list(body) == ["requests"]
    assert len(body["requests"]) == 1
    assert body["requests"][0]["repeatCell"]["fields"] == (
        "userEnteredFormat.backgroundColor,userEnteredFormat.backgroundColorStyle"
    )


def test_spreadsheet_404_is_google_file_not_found(monkeypatch) -> None:
    def opener(request, **_kwargs):
        raise HTTPError("url", 404, "nf", {}, io.BytesIO(_google_error(404, "notFound")))

    response = _run_with_opener(monkeypatch, opener)

    assert response["ok"] is False
    assert response["error_code"] == "google_file_not_found"
    assert response["definitely_no_external_effect"] is True


def test_missing_sheet_in_metadata_is_google_sheet_not_found(monkeypatch) -> None:
    from sheets import operations

    transport = FormatTransport()
    monkeypatch.setattr(operations, "SheetsTransport", lambda _token: transport)

    response = operations.handle_runtime(_payload(_input(sheet_id=5)))

    assert response["error_code"] == "google_sheet_not_found"
    assert transport.batches == []


@pytest.mark.parametrize(
    ("status", "reason", "google_status", "code"),
    [
        (403, "insufficientPermissions", "", "google_scope_required"),
        (403, "", "PERMISSION_DENIED", "provider_unavailable"),
        (403, "accessNotConfigured", "", "google_api_disabled"),
        (401, "", "", "google_reauthorization_required"),
        (404, "", "NOT_FOUND", "google_file_not_found"),
        (400, "badRequest", "INVALID_ARGUMENT", "provider_unavailable"),
    ],
)
def test_batch_update_rejections_map_to_safe_codes(
    monkeypatch, status, reason, google_status, code
) -> None:
    opener, calls = _metadata_then(
        HTTPError("url", status, "x", {}, io.BytesIO(_google_error(status, reason, google_status)))
    )

    response = _run_with_opener(monkeypatch, opener)

    assert response["ok"] is False
    assert response["error_code"] == code
    assert len(calls) == 2


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_batch_update_5xx_is_timeout_unknown_and_not_replayed(monkeypatch, status) -> None:
    opener, calls = _metadata_then(HTTPError("url", status, "x", {}, io.BytesIO(b"{}")))

    response = _run_with_opener(monkeypatch, opener)

    assert response["ok"] is False
    assert response["error_code"] == "timeout_unknown"
    assert response["external_effect_status"] == "timeout_unknown"
    assert response["definitely_no_external_effect"] is False
    assert response["http_status"] == status
    assert len(calls) == 2


def test_metadata_5xx_before_mutation_is_a_definite_failure(monkeypatch) -> None:
    calls: list = []

    def opener(request, **_kwargs):
        calls.append(request)
        raise HTTPError("url", 503, "x", {}, io.BytesIO(b"{}"))

    response = _run_with_opener(monkeypatch, opener)

    assert response["error_code"] == "provider_unavailable"
    assert response["definitely_no_external_effect"] is True
    assert [request.get_method() for request in calls] == ["GET"]


def test_missing_token_requires_reauthorization(monkeypatch) -> None:
    from sheets import operations

    response = operations.handle_runtime(_payload(_input(), secrets=False))

    assert response["error_code"] == "google_reauthorization_required"


def test_style_fields_carry_the_same_rgb_as_the_legacy_fields() -> None:
    from sheets.formatting import repeat_cell_request

    cell = repeat_cell_request(
        {"range": "20:20", "background_color": "#F4CCCC", "text_color": "#990000"}, 1
    )["repeatCell"]["cell"]["userEnteredFormat"]

    assert cell["backgroundColorStyle"] == {"rgbColor": cell["backgroundColor"]}
    text = cell["textFormat"]
    assert text["foregroundColorStyle"] == {"rgbColor": text["foregroundColor"]}
    # Separate objects, so a later change to one cannot alter the other.
    assert cell["backgroundColorStyle"]["rgbColor"] is not cell["backgroundColor"]


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_colour_strings_are_treated_as_absent(blank) -> None:
    from sheets.formatting import repeat_cell_request, validated_format_input

    normalized = validated_format_input(_input(background_color=blank, text_color="#990000"))
    assert "background_color" not in normalized
    assert normalized["text_color"] == "#990000"
    request = repeat_cell_request(normalized, 123)
    assert "backgroundColor" not in request["repeatCell"]["cell"]["userEnteredFormat"]
    assert "backgroundColor" not in request["repeatCell"]["fields"]

    normalized = validated_format_input(_input(background_color="#F4CCCC", text_color=blank))
    assert "text_color" not in normalized
    assert (
        "textFormat"
        not in repeat_cell_request(normalized, 123)["repeatCell"]["cell"]["userEnteredFormat"]
    )


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_colours_alone_still_need_one_formatting_input(blank) -> None:
    from sheets.errors import SheetsExtensionError
    from sheets.formatting import validated_format_input

    with pytest.raises(SheetsExtensionError) as exc_info:
        validated_format_input(_input(background_color=blank, text_color=blank))
    assert exc_info.value.code == "invalid_payload"
    assert "at least one" in exc_info.value.message

    assert validated_format_input(_input(background_color=blank, bold=True))["bold"] is True


def test_blank_colour_in_test_mode_with_no_other_input_is_invalid_payload() -> None:
    from sheets import operations

    response = operations.handle_runtime(_payload(_input(background_color=""), test_mode=True))

    assert response["error_code"] == "invalid_payload"

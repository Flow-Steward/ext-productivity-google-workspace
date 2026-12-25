"""Format sheet cells: one repeatCell request on one A1 range of one sheet."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .errors import SheetsExtensionError
from .ranges import column_name, column_number
from .reads import selected_sheet
from .validation import identifier
from .writes import _sheet_selector

_MESSAGE_RANGE = (
    'range must be an A1 range without a sheet name, such as "A20:Q20", "A:C" or "20:20"'
)

FORMAT_FIELDS = frozenset(
    {
        "connection_ref",
        "spreadsheet_id",
        "sheet_id",
        "sheet_title",
        "range",
        "background_color",
        "text_color",
        "bold",
        "clear_format",
    }
)

_CELL_RE = re.compile(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})")
_COLUMN_RE = re.compile(r"[A-Za-z]{1,3}")
_ROW_RE = re.compile(r"[1-9][0-9]{0,6}")
_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


@dataclass(frozen=True)
class FormatRange:
    """1-based inclusive bounds; None means the range is open on that side."""

    normalized: str
    start_row: int | None
    end_row: int | None
    start_column: int | None
    end_column: int | None

    def grid_range(self, sheet_id: int) -> dict[str, int]:
        result = {"sheetId": sheet_id}
        if self.start_row is not None:
            result["startRowIndex"] = self.start_row - 1
        if self.end_row is not None:
            result["endRowIndex"] = self.end_row
        if self.start_column is not None:
            result["startColumnIndex"] = self.start_column - 1
        if self.end_column is not None:
            result["endColumnIndex"] = self.end_column
        return result


def parse_format_range(value: Any) -> FormatRange:
    """Parse a strict A1 range relative to one sheet.

    Accepted: ``B3`` (one cell), ``A20:Q20`` (cells), ``A:C`` (whole columns),
    ``20:20`` (whole rows) and ``A2:Q`` (columns A to Q from row 2 down). Sheet names,
    ``$`` anchors, spaces and reversed bounds are refused.
    """
    # Only surrounding spaces are forgiven; a mapped value with a line break is refused.
    text = value.strip(" ") if isinstance(value, str) else ""
    if not text or len(text) > 32:
        raise SheetsExtensionError("invalid_payload", _MESSAGE_RANGE)
    pieces = text.split(":")
    if len(pieces) > 2:
        raise SheetsExtensionError("invalid_payload", _MESSAGE_RANGE)
    if len(pieces) == 1:
        column, row = _cell(pieces[0])
        return FormatRange(f"{column_name(column)}{row}", row, row, column, column)
    first, second = pieces
    if _CELL_RE.fullmatch(first) and _CELL_RE.fullmatch(second):
        start_column, start_row = _cell(first)
        end_column, end_row = _cell(second)
        _ordered(start_column, end_column)
        _ordered(start_row, end_row)
        return FormatRange(
            f"{column_name(start_column)}{start_row}:{column_name(end_column)}{end_row}",
            start_row,
            end_row,
            start_column,
            end_column,
        )
    if _CELL_RE.fullmatch(first) and _COLUMN_RE.fullmatch(second):
        start_column, start_row = _cell(first)
        end_column = _column(second)
        _ordered(start_column, end_column)
        return FormatRange(
            f"{column_name(start_column)}{start_row}:{column_name(end_column)}",
            start_row,
            None,
            start_column,
            end_column,
        )
    if _COLUMN_RE.fullmatch(first) and _COLUMN_RE.fullmatch(second):
        start_column = _column(first)
        end_column = _column(second)
        _ordered(start_column, end_column)
        return FormatRange(
            f"{column_name(start_column)}:{column_name(end_column)}",
            None,
            None,
            start_column,
            end_column,
        )
    if _ROW_RE.fullmatch(first) and _ROW_RE.fullmatch(second):
        start_row = int(first)
        end_row = int(second)
        _ordered(start_row, end_row)
        return FormatRange(f"{start_row}:{end_row}", start_row, end_row, None, None)
    raise SheetsExtensionError("invalid_payload", _MESSAGE_RANGE)


def parse_hex_color(value: Any, field: str) -> dict[str, float]:
    """Convert ``#RRGGBB`` to a Sheets Color with 0..1 channels."""
    if not isinstance(value, str) or not _COLOR_RE.fullmatch(value.strip()):
        raise SheetsExtensionError(
            "invalid_payload", f'{field} must be a hex colour such as "#F4CCCC"'
        )
    text = value.strip()
    return {
        "red": int(text[1:3], 16) / 255,
        "green": int(text[3:5], 16) / 255,
        "blue": int(text[5:7], 16) / 255,
    }


def validated_format_input(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) - FORMAT_FIELDS:
        raise SheetsExtensionError("invalid_payload", "Google Sheets format input is invalid")
    result: dict[str, Any] = {
        "connection_ref": identifier(value.get("connection_ref"), "connection_ref"),
        "spreadsheet_id": identifier(value.get("spreadsheet_id"), "spreadsheet_id"),
        "range": parse_format_range(value.get("range")).normalized,
        **_sheet_selector(value),
    }
    for field in ("background_color", "text_color"):
        raw = value.get(field)
        # An empty mapped value means "not given", like a missing field.
        if raw is not None and not (isinstance(raw, str) and not raw.strip()):
            parse_hex_color(value.get(field), field)
            result[field] = value.get(field).strip().upper()
    for field in ("bold", "clear_format"):
        if value.get(field) is not None:
            if not isinstance(value.get(field), bool):
                raise SheetsExtensionError("invalid_payload", f"{field} must be true or false")
            result[field] = value.get(field)
    if not (
        "background_color" in result
        or "text_color" in result
        or "bold" in result
        or result.get("clear_format") is True
    ):
        raise SheetsExtensionError(
            "invalid_payload",
            "Provide at least one of background_color, text_color, bold or clear_format",
        )
    return result


def repeat_cell_request(normalized: Mapping[str, Any], sheet_id: int) -> dict[str, Any]:
    """Build the single repeatCell request whose field mask names only what is set."""
    grid_range = parse_format_range(normalized["range"]).grid_range(sheet_id)
    cell_format: dict[str, Any] = {}
    fields: list[str] = []
    if "background_color" in normalized:
        background = parse_hex_color(normalized["background_color"], "background_color")
        # The *Style field wins over the legacy one in Google's model, so a theme colour
        # set in the Sheets UI would otherwise keep showing; both are written alike.
        cell_format["backgroundColor"] = background
        cell_format["backgroundColorStyle"] = {"rgbColor": dict(background)}
        fields.extend(
            ["userEnteredFormat.backgroundColor", "userEnteredFormat.backgroundColorStyle"]
        )
    text_format: dict[str, Any] = {}
    if "text_color" in normalized:
        foreground = parse_hex_color(normalized["text_color"], "text_color")
        text_format["foregroundColor"] = foreground
        text_format["foregroundColorStyle"] = {"rgbColor": dict(foreground)}
        fields.extend(
            [
                "userEnteredFormat.textFormat.foregroundColor",
                "userEnteredFormat.textFormat.foregroundColorStyle",
            ]
        )
    if "bold" in normalized:
        text_format["bold"] = normalized["bold"]
        fields.append("userEnteredFormat.textFormat.bold")
    if text_format:
        cell_format["textFormat"] = text_format
    if normalized.get("clear_format") is True:
        # Resets every user-entered format of the range; anything set above is
        # then applied on the cleared cells.
        fields = ["userEnteredFormat"]
    if not fields:
        raise SheetsExtensionError(
            "invalid_payload",
            "Provide at least one of background_color, text_color, bold or clear_format",
        )
    return {
        "repeatCell": {
            "range": grid_range,
            "cell": {"userEnteredFormat": cell_format},
            "fields": ",".join(fields),
        }
    }


def format_google_sheet_range(
    sheets_transport: Any,
    root_payload: dict[str, Any],
    operation_input: Mapping[str, Any],
) -> dict[str, Any]:
    del root_payload  # Formatting is idempotent: no operation marker is needed.
    normalized = validated_format_input(operation_input)
    spreadsheet_id = normalized["spreadsheet_id"]
    metadata = sheets_transport.spreadsheet_metadata(spreadsheet_id)
    sheet = selected_sheet(metadata, normalized)
    parsed = parse_format_range(normalized["range"])
    if (parsed.end_row or parsed.start_row or 0) > sheet["row_count"] or (
        parsed.end_column or 0
    ) > sheet["column_count"]:
        raise SheetsExtensionError("invalid_payload", "range exceeds the selected sheet grid")
    sheets_transport.batch_update(
        spreadsheet_id, [repeat_cell_request(normalized, sheet["sheet_id"])]
    )
    return {
        "spreadsheet_id": spreadsheet_id,
        "sheet_id": sheet["sheet_id"],
        "range": parsed.normalized,
    }


def _cell(value: str) -> tuple[int, int]:
    match = _CELL_RE.fullmatch(value)
    if not match:
        raise SheetsExtensionError("invalid_payload", _MESSAGE_RANGE)
    return _column(match.group(1)), int(match.group(2))


def _column(value: str) -> int:
    if not _COLUMN_RE.fullmatch(value):
        raise SheetsExtensionError("invalid_payload", _MESSAGE_RANGE)
    return column_number(value)


def _ordered(start: int, end: int) -> None:
    if start > end:
        raise SheetsExtensionError("invalid_payload", "range bounds are reversed")


__all__ = [
    "FORMAT_FIELDS",
    "FormatRange",
    "format_google_sheet_range",
    "parse_format_range",
    "parse_hex_color",
    "repeat_cell_request",
    "validated_format_input",
]

"""Canonical Roster Scout workbook rendering shared by every report flow."""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

import requests
import xlsxwriter
from PIL import Image, ImageDraw
from xlsxwriter.utility import xl_pixel_width

from .pearatings_source import PearSourceError
from .pearatings_teams import pear_team_colors, pear_team_logo
from .team_logos import archive_logo_png

DEFAULT_PALETTE = {
    "primary": "#1E3A5F",
    "primary_text": "#FFFFFF",
    "accent": "#C9A227",
    "band": "#F2F5F8",
    "border": "#D9E0E7",
}
PEAR_CREDIT_LOGO = Path(__file__).resolve().parents[1] / "static" / "brand" / "pearatings.png"


@dataclass(frozen=True)
class WorkbookColumn:
    group: str
    header: str
    key: str
    kind: str = "text"
    width: float = 9
    performance_direction: str | None = None


PLAYER_COLUMNS = (
    WorkbookColumn("Player", "Name", "Name", width=24),
    WorkbookColumn("Player", "#", "#", "integer", 5),
    WorkbookColumn("Player", "Position", "Position", width=11),
    WorkbookColumn("Player", "Class", "Class", width=8),
)

HITTER_COLUMNS = PLAYER_COLUMNS + (
    WorkbookColumn("Season Stats", "G", "G", "integer", 6),
    WorkbookColumn("Season Stats", "GS", "GS", "integer", 6),
    WorkbookColumn("Season Stats", "PA", "PA", "integer", 7),
    WorkbookColumn("Season Stats", "AB", "AB", "integer", 7),
    WorkbookColumn("Season Stats", "H", "H", "integer", 6),
    WorkbookColumn("Season Stats", "2B", "2B", "integer", 6),
    WorkbookColumn("Season Stats", "3B", "3B", "integer", 6),
    WorkbookColumn("Season Stats", "HR", "HR", "integer", 6),
    WorkbookColumn("Season Stats", "RBI", "RBI", "integer", 7),
    WorkbookColumn("Season Stats", "R", "R", "integer", 6),
    WorkbookColumn("Season Stats", "BB", "BB", "integer", 6),
    WorkbookColumn("Season Stats", "SO", "SO", "integer", 6),
    WorkbookColumn("Season Stats", "SB", "SB", "integer", 6),
    WorkbookColumn("Season Stats", "AVG", "AVG", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "OBP", "OBP", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "SLG", "SLG", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "OPS", "OPS", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "ISO", "ISO", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "BB%", "BB%", "percent", 8, "higher"),
    WorkbookColumn("Season Stats", "K%", "K%", "percent", 8, "lower"),
    WorkbookColumn("Season Stats", "BABIP", "BABIP", "three", 8, "higher"),
    WorkbookColumn("Season Stats", "wOBA", "wOBA", "three", 8, "higher"),
    WorkbookColumn("Last 10", "Games", "Last 10 G", "integer", 8),
    WorkbookColumn("Last 10", "PA", "Last 10 PA", "integer", 8),
    WorkbookColumn("Last 10", "AB", "Last 10 AB", "integer", 8),
    WorkbookColumn("Last 10", "AVG", "Last 10 AVG", "three", 9, "higher"),
    WorkbookColumn("Last 10", "OPS", "Last 10 OPS", "three", 9, "higher"),
    WorkbookColumn("Last 10", "K%", "Last 10 K%", "percent", 9, "lower"),
    WorkbookColumn("Conference Stats", "G", "Conference G", "integer", 8),
    WorkbookColumn("Conference Stats", "PA", "Conference PA", "integer", 9),
    WorkbookColumn("Conference Stats", "AB", "Conference AB", "integer", 9),
    WorkbookColumn("Conference Stats", "AVG", "Conference AVG", "three", 10, "higher"),
    WorkbookColumn("Conference Stats", "OPS", "Conference OPS", "three", 10, "higher"),
    WorkbookColumn("Conference Stats", "K%", "Conference K%", "percent", 10, "lower"),
)

PITCHER_COLUMNS = PLAYER_COLUMNS + (
    WorkbookColumn("Season Stats", "G", "G", "integer", 6),
    WorkbookColumn("Season Stats", "GS", "GS", "integer", 6),
    WorkbookColumn("Season Stats", "IP", "IP", width=7),
    WorkbookColumn("Season Stats", "W", "W", "integer", 6),
    WorkbookColumn("Season Stats", "L", "L", "integer", 6),
    WorkbookColumn("Season Stats", "SV", "SV", "integer", 6),
    WorkbookColumn("Season Stats", "H", "H", "integer", 6),
    WorkbookColumn("Season Stats", "ER", "ER", "integer", 6),
    WorkbookColumn("Season Stats", "BB", "BB", "integer", 6),
    WorkbookColumn("Season Stats", "SO", "SO", "integer", 6),
    WorkbookColumn("Season Stats", "HR", "HR", "integer", 6),
    WorkbookColumn("Season Stats", "BF", "BF", "integer", 7),
    WorkbookColumn("Season Stats", "ERA", "ERA", "two", 8, "lower"),
    WorkbookColumn("Season Stats", "WHIP", "WHIP", "two", 8, "lower"),
    WorkbookColumn("Season Stats", "K/9", "K/9", "two", 8, "higher"),
    WorkbookColumn("Season Stats", "BB/9", "BB/9", "two", 8, "lower"),
    WorkbookColumn("Season Stats", "H/9", "H/9", "two", 8, "lower"),
    WorkbookColumn("Season Stats", "HR/9", "HR/9", "two", 8, "lower"),
    WorkbookColumn("Season Stats", "K/BB", "K/BB", "two", 8, "higher"),
    WorkbookColumn("Season Stats", "K%", "K%", "percent", 8, "higher"),
    WorkbookColumn("Season Stats", "BB%", "BB%", "percent", 8, "lower"),
    WorkbookColumn("Season Stats", "BABIP", "BABIP", "three", 8, "lower"),
    WorkbookColumn("Season Stats", "FIP", "FIP", "two", 8, "lower"),
    WorkbookColumn("Last 10", "Games", "Last 10 G", "integer", 8),
    WorkbookColumn("Last 10", "IP", "Last 10 IP", width=8),
    WorkbookColumn("Last 10", "ERA", "Last 10 ERA", "two", 9, "lower"),
    WorkbookColumn("Last 10", "WHIP", "Last 10 WHIP", "two", 10, "lower"),
    WorkbookColumn("Last 10", "K/9", "Last 10 K/9", "two", 9, "higher"),
    WorkbookColumn("Conference Stats", "G", "Conference G", "integer", 8),
    WorkbookColumn("Conference Stats", "IP", "Conference IP", width=9),
    WorkbookColumn("Conference Stats", "ERA", "Conference ERA", "two", 10, "lower"),
    WorkbookColumn("Conference Stats", "WHIP", "Conference WHIP", "two", 11, "lower"),
    WorkbookColumn("Conference Stats", "K/9", "Conference K/9", "two", 10, "higher"),
)


def populated_columns(rows, columns):
    """Keep identity columns and omit stat columns with no published values."""
    identity_keys = {column.key for column in PLAYER_COLUMNS}
    return tuple(
        column
        for column in columns
        if column.key in identity_keys
        or any(row.get(column.key) not in (None, "") for row in rows)
    )


def workbook_download_name(
    team_name: str,
    *,
    generated_on: date | None = None,
) -> str:
    """Return a safe team-and-date filename shared by every export flow."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', " ", team_name)
    name = " ".join(name.split())[:150].strip(" .") or "Team"
    report_date = generated_on or datetime.now(UTC).date()
    return f"{name} {report_date:%m-%d-%y}.xlsx"


def excel_value(kind: str, value):
    """Convert stat strings to useful Excel number types where semantics allow."""
    if value is None or value == "":
        return ""
    text = str(value).strip()
    try:
        if kind == "integer" and re.fullmatch(r"-?\d+", text):
            return int(text)
        if kind in {"three", "two", "percent"}:
            return float(text)
    except ValueError:
        pass
    return text


@lru_cache(maxsize=1024)
def load_ncaa_logo_png(team_id: str) -> bytes:
    """Load and normalize the same official NCAA logo used by the homepage."""
    if not team_id.isascii() or not team_id.isdigit() or len(team_id) > 6:
        raise ValueError("invalid NCAA team id")
    url = f"https://web2.ncaa.org/ncaa_style/img/All_Logos/sm/{team_id}.gif"
    response = requests.get(url, timeout=8, stream=True)
    content = bytearray()
    try:
        response.raise_for_status()
        for chunk in response.iter_content(16384):
            content.extend(chunk)
            if len(content) > 256_000:
                raise ValueError("Logo is too large")
    finally:
        response.close()
    image = Image.open(io.BytesIO(content))
    if image.width * image.height > 1_000_000:
        raise ValueError("Logo dimensions are too large")
    image = image.convert("RGBA")
    for x in range(image.width):
        for y in (0, image.height - 1):
            if min(image.getpixel((x, y))[:3]) >= 245:
                ImageDraw.floodfill(image, (x, y), (255, 255, 255, 0), thresh=25)
    for y in range(image.height):
        for x in (0, image.width - 1):
            pixel = image.getpixel((x, y))
            if min(pixel[:3]) >= 245 and pixel[3]:
                ImageDraw.floodfill(image, (x, y), (255, 255, 255, 0), thresh=25)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def _mix_rgb(first, second, second_weight):
    return tuple(
        round(a * (1 - second_weight) + b * second_weight)
        for a, b in zip(first, second)
    )


def _relative_luminance(rgb):
    channels = []
    for channel in rgb:
        value = channel / 255
        channels.append(
            value / 12.92
            if value <= 0.04045
            else ((value + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(first, second):
    light, dark = sorted(
        (_relative_luminance(first), _relative_luminance(second)), reverse=True
    )
    return (light + 0.05) / (dark + 0.05)


def _team_palette(primary, accent):
    white = (255, 255, 255)
    dark_text = (24, 32, 42)
    return {
        "primary": _rgb_to_hex(primary),
        "primary_text": _rgb_to_hex(
            white if _contrast_ratio(primary, white) >= _contrast_ratio(primary, dark_text) else dark_text
        ),
        "accent": _rgb_to_hex(accent),
        "band": _rgb_to_hex(_mix_rgb(primary, white, 0.93)),
        "border": _rgb_to_hex(_mix_rgb(primary, white, 0.82)),
    }


def logo_palette(logo_png: bytes | None) -> dict[str, str]:
    """Extract the homepage workbook palette from a visible school logo."""
    if not logo_png:
        return dict(DEFAULT_PALETTE)
    try:
        image = Image.open(io.BytesIO(logo_png)).convert("RGBA")
        image.thumbnail((160, 160), Image.Resampling.LANCZOS)
        pixels = (
            image.get_flattened_data()
            if hasattr(image, "get_flattened_data")
            else image.getdata()
        )
        opaque = [
            pixel[:3]
            for pixel in pixels
            if pixel[3] >= 96 and not all(channel >= 245 for channel in pixel[:3])
        ]
        if not opaque:
            return dict(DEFAULT_PALETTE)
        sample = Image.new("RGB", (len(opaque), 1))
        sample.putdata(opaque)
        quantized = sample.quantize(colors=12, method=Image.Quantize.MEDIANCUT)
        palette = quantized.getpalette()
        candidates = []
        for count, index in quantized.getcolors() or []:
            rgb = tuple(palette[index * 3:index * 3 + 3])
            brightness = sum(rgb) / (3 * 255)
            saturation = (max(rgb) - min(rgb)) / 255
            if brightness > 0.96:
                continue
            candidates.append((count * (0.65 + 1.8 * saturation), count, rgb))
        if not candidates:
            return dict(DEFAULT_PALETTE)
        candidates.sort(reverse=True)
        primary = candidates[0][2]
        accent = next(
            (
                rgb
                for _, _, rgb in candidates[1:]
                if sum((a - b) ** 2 for a, b in zip(primary, rgb)) ** 0.5 >= 70
            ),
            _mix_rgb(primary, (255, 255, 255), 0.38),
        )
        return _team_palette(primary, accent)
    except (OSError, ValueError, TypeError):
        return dict(DEFAULT_PALETTE)


def workbook_branding(
    *,
    school_name: str,
    generated_on: date,
    team_id: str | None = None,
    subtitle: str | None = None,
    pear_identity: tuple[str, str] | None = None,
) -> dict:
    """Resolve deterministic school branding for a canonical NCAA identity."""
    logo_png = archive_logo_png(str(team_id)) if team_id else None
    colors = None
    if pear_identity:
        school_name, division = pear_identity
        if logo_png is None:
            try:
                logo_png = pear_team_logo(school_name, division)
            except (PearSourceError, OSError, ValueError):
                pass
        try:
            colors = pear_team_colors(school_name, division)
        except (PearSourceError, OSError, ValueError):
            pass
    if logo_png is None and team_id:
        try:
            logo_png = load_ncaa_logo_png(str(team_id))
        except (requests.RequestException, OSError, ValueError):
            pass
    return {
        "school_name": school_name,
        "generated_on": generated_on,
        "subtitle": subtitle,
        "logo_png": logo_png,
        "palette": (
            _team_palette(*(tuple(bytes.fromhex(color[1:])) for color in colors))
            if colors else logo_palette(logo_png)
        ),
    }


def _column_width_pixels(width: float) -> int:
    return round(width * 7 + 5)


def _lockup_last_column(column_widths, school_name, date_text, text_start_col=1, *, extend=False):
    required_width = max(
        round(xl_pixel_width(school_name) * 1.6),
        round(xl_pixel_width(date_text) * 1.08),
    ) + 24
    accumulated_width = 0
    last_col = min(max(3, text_start_col), len(column_widths) - 1)
    for col_index in range(text_start_col, len(column_widths)):
        accumulated_width += _column_width_pixels(column_widths[col_index])
        if col_index >= last_col and accumulated_width >= required_width:
            return col_index
    extra_columns = math.ceil(max(0, required_width - accumulated_width) / _column_width_pixels(9)) if extend else 0
    return len(column_widths) - 1 + extra_columns


def _write_pear_credit(workbook, worksheet, date_text, start_col, end_col, date_format):
    credit_format = workbook.add_format({
        "font_name": "Arial", "font_size": 8, "font_color": "#555B68",
    })
    worksheet.merge_range(1, start_col, 1, end_col, "", date_format)
    worksheet.write_rich_string(
        1, start_col, date_format, date_text + "\n", credit_format,
        "      Data from PEARatings", date_format,
    )
    with Image.open(PEAR_CREDIT_LOGO) as logo:
        scale = min(12 / logo.width, 12 / logo.height)
    worksheet.insert_image(1, start_col, str(PEAR_CREDIT_LOGO), {
        "x_offset": 1, "y_offset": 19, "x_scale": scale, "y_scale": scale,
        "object_position": 1, "description": "PEARatings logo",
    })


def _name_text_width(text):
    return math.ceil(xl_pixel_width(text) * 1.08)


def _name_column_pixels(rows):
    longest = max((_name_text_width(str(row.get("Name") or "")) for row in rows), default=0)
    return min(240, max(96, longest + 14))


def _name_line_count(text, width):
    if _name_text_width(text) <= width:
        return 1
    lines = 1
    remaining = width
    gap = _name_text_width(" ")
    for word in text.split():
        pixels = _name_text_width(word)
        spacing = gap if remaining != width else 0
        if pixels + spacing <= remaining:
            remaining -= pixels + spacing
        else:
            lines += int(remaining != width)
            overflow = (pixels - 1) // width
            lines += overflow
            remaining = width - (pixels - overflow * width)
    return lines


def _pear_team_heading(school_name, summary):
    rank = summary.get("pcr_rank")
    title = f"{school_name} #{rank}" if type(rank) is int and 1 <= rank <= 25 else school_name
    overall = summary.get("overall_record")
    conference = summary.get("conference_record")
    if not overall:
        return title, ""
    record = f"{overall} ({conference})" if conference else overall
    return title, record.replace("–", "-")


def _write_worksheet(workbook, title, rows, columns, branding=None):
    worksheet = workbook.add_worksheet(title)
    worksheet.hide_gridlines(2)
    branding = branding or {}
    palette = branding.get("palette") or DEFAULT_PALETTE
    school_name = branding.get("school_name", "Axis Baseball")
    generated_on = branding.get("generated_on")
    logo_png = branding.get("logo_png")
    pear_credit = branding.get("source_credit") == "PEARatings"
    team_title, team_record = (
        _pear_team_heading(school_name, branding.get("team_summary") or {})
        if pear_credit else (school_name, "")
    )
    first_group_row = 2 if branding else 0
    first_header_row = first_group_row + 1
    first_data_row = first_header_row + 1
    last_col = len(columns) - 1
    last_header_col = last_col
    if pear_credit:
        worksheet.freeze_panes(0, 1)
    else:
        worksheet.freeze_panes(first_data_row, len(PLAYER_COLUMNS))
    worksheet.set_tab_color(palette["primary"])
    worksheet.set_zoom(90)

    header_format = workbook.add_format({
        "bold": True, "font_name": "Arial", "font_size": 10,
        "font_color": palette["primary_text"], "bg_color": palette["primary"],
        "align": "left", "valign": "vcenter", "bottom": 2,
        "bottom_color": palette["accent"],
    })
    group_format = workbook.add_format({
        "bold": True, "font_name": "Arial", "font_size": 10,
        "font_color": palette["primary"], "bg_color": palette["band"],
        "align": "left", "valign": "vcenter", "left": 1, "right": 1,
        "top": 1, "bottom": 1, "border_color": palette["border"],
    })
    title_format = workbook.add_format({
        "bold": True, "font_name": "Arial", "font_size": 16,
        "font_color": palette["primary"], "align": "left", "valign": "vcenter",
        "text_wrap": not pear_credit or bool(team_record), "shrink": pear_credit and not team_record,
    })
    subtitle_format = workbook.add_format({
        "bold": True, "font_name": "Arial", "font_size": 10.5,
        "font_color": palette["primary"], "align": "left", "valign": "top",
        "text_wrap": pear_credit,
    })
    lockup_format = workbook.add_format({
        "bg_color": "#FFFFFF", "align": "left", "valign": "vcenter",
    })

    def body_format(number_format=None, banded=False, bold=False, wrap=False):
        properties = {
            "font_name": "Arial", "font_size": 10, "font_color": "#20262E",
            "align": "left", "valign": "vcenter", "bottom": 1,
            "bottom_color": palette["border"],
        }
        if number_format:
            properties["num_format"] = number_format
        if banded:
            properties["bg_color"] = palette["band"]
        if bold:
            properties["bold"] = True
        if wrap:
            properties["text_wrap"] = True
        return workbook.add_format(properties)

    formats = {}
    for banded in (False, True):
        for kind, number_format in (
            ("text", None),
            ("integer", "0"),
            ("three", "0.000"),
            ("two", "0.00"),
            ("percent", "0.0%"),
        ):
            formats[(kind, banded, False)] = body_format(number_format, banded)
            formats[(kind, banded, True)] = body_format(number_format, banded, True)

    name_width = _name_column_pixels(rows) if pear_credit else None
    wrapped_name_formats = {
        banded: body_format(banded=banded, bold=True, wrap=True) for banded in (False, True)
    } if pear_credit else {}
    column_widths = []
    for col_index, column in enumerate(columns):
        if name_width and column.key == "Name":
            column_widths.append((name_width - 5) / 7)
            worksheet.set_column_pixels(col_index, col_index, name_width)
            continue
        content_width = max(
            [len(column.header)]
            + [len(str(player.get(column.key, "") or "")) for player in rows]
        )
        width = min(max(content_width + 2, column.width), max(column.width, 34))
        column_widths.append(width)
        worksheet.set_column(col_index, col_index, width)

    if branding:
        title_row_height = 42
        subtitle_row_height = 32 if pear_credit else 30
        worksheet.set_row(0, title_row_height)
        worksheet.set_row(1, subtitle_row_height)
        if branding.get("subtitle"):
            date_text = str(branding["subtitle"]).upper()
        elif isinstance(generated_on, date):
            date_text = (
                f"{generated_on.strftime('%B')} {generated_on.day}, "
                f"{generated_on.year}"
            ).upper()
        else:
            date_text = str(generated_on or date.today().isoformat()).upper()
        if branding.get("source_credit") and not pear_credit:
            date_text = f"{date_text} · Data from {branding['source_credit']}"
        last_player_col = len(PLAYER_COLUMNS) - 1
        text_start = int(bool(logo_png))
        title_end = last_player_col if logo_png else last_col
        if pear_credit:
            title_end = _lockup_last_column(column_widths, team_title, date_text, text_start, extend=True)
            if title_end > last_col:
                worksheet.set_column(len(column_widths), title_end, 9)
                last_header_col = title_end
        worksheet.merge_range(0, text_start, 0, title_end, "" if team_record else team_title, title_format)
        if team_record:
            record_format = workbook.add_format({
                "font_name": "Arial", "font_size": 12, "bold": True, "font_color": palette["primary"],
            })
            worksheet.write_rich_string(
                0, text_start, title_format, team_title + "\n", record_format, team_record, title_format,
            )
        if logo_png:
            with Image.open(io.BytesIO(logo_png)) as logo:
                width, height = logo.size
            scale = min(82 / max(width, 1), 72 / max(height, 1))
            logo_width = width * scale
            logo_height = height * scale
            first_column_pixels = _column_width_pixels(column_widths[0])
            first_two_rows_pixels = round((title_row_height + subtitle_row_height) * 4 / 3)
            logo_x_offset = max(0, round((first_column_pixels - logo_width) / 2))
            logo_y_offset = max(0, round((first_two_rows_pixels - logo_height) / 2))
            worksheet.merge_range(0, 0, 1, 0, "", lockup_format)
            if not pear_credit:
                lockup_last_col = _lockup_last_column(column_widths, school_name, date_text)
                worksheet.merge_range(1, 1, 1, lockup_last_col, date_text, subtitle_format)
            worksheet.insert_image(0, 0, "school-logo.png", {
                "image_data": io.BytesIO(logo_png), "x_offset": logo_x_offset,
                "y_offset": logo_y_offset, "x_scale": scale, "y_scale": scale,
                "object_position": 1, "description": f"{school_name} logo",
            })
        elif not pear_credit:
            worksheet.merge_range(1, 0, 1, last_col, date_text, subtitle_format)
        if pear_credit:
            _write_pear_credit(workbook, worksheet, date_text, text_start, title_end, subtitle_format)

    worksheet.set_row(first_group_row, 22)
    group_start = 0
    while group_start < len(columns):
        group_name = columns[group_start].group
        group_end = group_start
        while (
            group_end + 1 < len(columns)
            and columns[group_end + 1].group == group_name
        ):
            group_end += 1
        if group_start == group_end:
            worksheet.write(first_group_row, group_start, group_name, group_format)
        else:
            worksheet.merge_range(
                first_group_row,
                group_start,
                first_group_row,
                group_end,
                group_name,
                group_format,
            )
        group_start = group_end + 1

    worksheet.set_row(first_header_row, 26)
    for col, column in enumerate(columns):
        worksheet.write(first_header_row, col, column.header, header_format)
    for row_index, player in enumerate(rows, start=first_data_row):
        name = str(player.get("Name") or "")
        name_lines = _name_line_count(name, name_width - 14) if name_width else 1
        worksheet.set_row(row_index, 21 if name_lines == 1 else name_lines * 15 + 5)
        banded = (row_index - first_data_row) % 2 == 1
        for col_index, column in enumerate(columns):
            raw_value = player.get(column.key, "")
            value = excel_value(column.kind, raw_value)
            kind = column.kind if isinstance(value, (int, float)) else "text"
            cell_format = (
                wrapped_name_formats[banded] if column.key == "Name" and name_lines > 1
                else formats[(kind, banded, column.key == "Name")]
            )
            worksheet.write(row_index, col_index, value, cell_format)
    if rows:
        cold_color = "#FFC7CE"
        neutral_color = "#FFF2CC"
        hot_color = "#C6EFCE"
        for col_index, column in enumerate(columns):
            if column.performance_direction not in {"higher", "lower"}:
                continue
            higher_is_better = column.performance_direction == "higher"
            worksheet.conditional_format(
                first_data_row,
                col_index,
                first_data_row + len(rows) - 1,
                col_index,
                {
                    "type": "3_color_scale",
                    "min_color": cold_color if higher_is_better else hot_color,
                    "mid_color": neutral_color,
                    "max_color": hot_color if higher_is_better else cold_color,
                },
            )
    last_row = first_header_row + max(len(rows), 1)
    worksheet.autofilter(
        first_header_row,
        0,
        first_header_row + len(rows),
        last_col,
    )
    worksheet.set_landscape()
    worksheet.fit_to_pages(1, 0)
    worksheet.repeat_rows(first_group_row, first_header_row)
    worksheet.set_margins(left=0.35, right=0.35, top=0.55, bottom=0.55)
    worksheet.print_area(0, 0, last_row, last_header_col)
    worksheet.set_footer(f"&L{school_name} Baseball&C{title}&RPage &P of &N")


def create_workbook(hitters, pitchers, branding=None) -> io.BytesIO:
    """Build the canonical two-tab workbook used by all product entry points."""
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {
        "in_memory": True,
        "strings_to_formulas": False,
        "strings_to_urls": False,
    })
    school_name = (branding or {}).get("school_name", "Axis Baseball")
    generated_on = (branding or {}).get("generated_on")
    created_at = (
        datetime.combine(generated_on, datetime.min.time())
        if isinstance(generated_on, date)
        else datetime(2000, 1, 1)
    )
    workbook.set_properties({
        "title": f"{school_name} Baseball Roster Scout",
        "subject": "Baseball roster and season statistics",
        "author": "Axis Baseball",
        "company": "Axis Baseball",
        "created": created_at,
        **({"comments": f"Data from {branding['source_credit']}"}
           if branding and branding.get("source_credit") else {}),
    })
    _write_worksheet(
        workbook,
        "Hitters",
        hitters,
        populated_columns(hitters, HITTER_COLUMNS),
        branding,
    )
    _write_worksheet(
        workbook,
        "Pitchers",
        pitchers,
        populated_columns(pitchers, PITCHER_COLUMNS),
        branding,
    )
    workbook.close()
    output.seek(0)
    return output

"""結果を、プログラミングを知らない人でも見やすい Excel ファイルにする。

見出しの色付け・先頭行の固定・フィルター・列幅の調整をまとめて行う。
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14)
NOTE_FONT = Font(color="595959")
LINK_FONT = Font(color="0563C1", underline="single")
MAX_COLUMN_WIDTH = 80


@dataclass
class Column:
    header: str
    width: int | None = None  # None なら中身に合わせる
    number_format: str | None = None  # 例: "#,##0" "0.0%"
    wrap: bool = False  # 長い文章を折り返す
    link: bool = False  # 値を URL としてリンクにする


@dataclass
class Sheet:
    name: str
    columns: Sequence[Column]
    rows: Sequence[Sequence[Any]]
    title: str | None = None  # 表の上に出す見出し
    notes: Sequence[str] = ()  # 見出しの下に出す補足（取得日など）
    # 行ごとの文字色: 行 → "RRGGBB" か None（値上げを赤にする、など）
    row_colors: Sequence[str | None] = field(default_factory=list)


def _display_width(value: Any) -> int:
    """全角文字を 2 文字分として、セルの見た目の幅を求める。"""
    text = "" if value is None else str(value)
    return sum(2 if ord(c) > 0x2E80 else 1 for c in text)


def _write_sheet(ws, sheet: Sheet) -> None:
    row_no = 1
    if sheet.title:
        ws.cell(row=row_no, column=1, value=sheet.title).font = TITLE_FONT
        row_no += 1
    for note in sheet.notes:
        ws.cell(row=row_no, column=1, value=note).font = NOTE_FONT
        row_no += 1
    if sheet.title or sheet.notes:
        row_no += 1  # 表との間を 1 行あける

    header_row = row_no
    for col_no, column in enumerate(sheet.columns, start=1):
        cell = ws.cell(row=header_row, column=col_no, value=column.header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for i, values in enumerate(sheet.rows):
        excel_row = header_row + 1 + i
        color = sheet.row_colors[i] if i < len(sheet.row_colors) else None
        for col_no, (column, value) in enumerate(
            zip(sheet.columns, values, strict=True), start=1
        ):
            cell = ws.cell(row=excel_row, column=col_no, value=value)
            if column.number_format:
                cell.number_format = column.number_format
            if column.wrap:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            if column.link and value:
                cell.hyperlink = str(value)
                cell.font = LINK_FONT
            elif color:
                cell.font = Font(color=color)

    for col_no, column in enumerate(sheet.columns, start=1):
        if column.width is not None:
            width = column.width
        else:
            longest = max(
                [_display_width(column.header)]
                + [_display_width(r[col_no - 1]) for r in sheet.rows]
            )
            width = min(longest + 2, MAX_COLUMN_WIDTH)
        ws.column_dimensions[get_column_letter(col_no)].width = width

    # 見出し行を固定し、フィルター（並べ替え・絞り込み）を付ける
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    if sheet.rows:
        last_col = get_column_letter(len(sheet.columns))
        ws.auto_filter.ref = f"A{header_row}:{last_col}{header_row + len(sheet.rows)}"


def save_workbook(path: Path, sheets: Sequence[Sheet]) -> None:
    """シートを順に書き込んで .xlsx として保存する。"""
    workbook = Workbook()
    workbook.remove(workbook.active)
    for sheet in sheets:
        _write_sheet(workbook.create_sheet(sheet.name[:31]), sheet)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)

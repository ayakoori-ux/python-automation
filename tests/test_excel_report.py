from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from lib.excel_report import Column, Sheet, save_workbook
from scripts import price_watch as pw


def test_save_workbook_layout(tmp_path: Path) -> None:
    path = tmp_path / "out.xlsx"
    save_workbook(
        path,
        [
            Sheet(
                name="一覧",
                title="タイトル",
                notes=["補足"],
                columns=[Column("名前"), Column("価格", number_format="#,##0")],
                rows=[["りんご", 1980], ["みかん", 300]],
                row_colors=["C00000", None],
            )
        ],
    )

    ws = load_workbook(path)["一覧"]
    assert ws["A1"].value == "タイトル"
    assert ws["A2"].value == "補足"
    assert [ws["A4"].value, ws["B4"].value] == ["名前", "価格"]  # 1 行あけて見出し
    assert ws["B5"].value == 1980
    assert ws["B5"].number_format == "#,##0"
    assert ws.freeze_panes == "A5"
    assert ws.auto_filter.ref == "A4:B6"
    assert ws["A5"].font.color.rgb.endswith("C00000")


def test_price_watch_excel_sheets(tmp_path: Path) -> None:
    records = [
        pw.PriceRecord(
            "商品A", "家電", "A社", "https://a.example/1", Decimal(1100), "¥1,100"
        ),
        pw.PriceRecord(
            "商品A", "家電", "B社", "https://b.example/1", Decimal(1050), "¥1,050"
        ),
    ]
    failures = [pw.Failure("商品B", "https://c.example/1", "HTTP 404")]
    previous = {"https://a.example/1": pw.PreviousPrice(Decimal(1000), "¥1,000")}

    sheets = pw.build_excel_sheets(
        records, failures, previous, date(2026, 12, 15), date(2026, 12, 8)
    )
    path = tmp_path / "report.xlsx"
    save_workbook(path, sheets)
    wb = load_workbook(path)

    assert wb.sheetnames == ["価格比較", "取得失敗"]
    ws = wb["価格比較"]
    header_row = next(r for r in range(1, 10) if ws.cell(r, 1).value == "カテゴリ")
    rows = [
        [c.value for c in row]
        for row in ws.iter_rows(min_row=header_row + 1, max_row=header_row + 2)
    ]
    # 価格の安い順: B社（新規・最安）、A社（値上げ）
    assert rows[0][:9] == ["家電", "商品A", "B社", 1050, None, None, None, "新規", "◎"]
    assert rows[1][:9] == ["家電", "商品A", "A社", 1100, 1000, 100, 0.1, "値上げ", None]
    assert ws.cell(header_row + 2, 4).number_format == "#,##0"
    assert wb["取得失敗"]["A5"].value == "商品B"

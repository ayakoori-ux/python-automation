from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from lib.polite_http import FetchError
from scripts import price_watch as pw

SITES = {"shop-a.example": pw.SiteConfig("A社", "span.price")}


class FakeSession:
    """URL → HTML / 例外 を返す、通信しない PoliteSession の代わり。"""

    def __init__(self, pages: dict[str, bytes | Exception]) -> None:
        self.pages = pages

    def fetch(self, url: str) -> bytes:
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("£51.77", Decimal("51.77")),
        ("¥1,980", Decimal(1980)),
        ("1,980円（税込）", Decimal(1980)),
        ("価格未定", None),
    ],
)
def test_parse_price(text: str, expected: Decimal | None) -> None:
    assert pw.parse_price(text) == expected


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp932"])
def test_load_targets_reads_excel_encodings(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "targets.csv"
    path.write_text(
        "商品名,URL,カテゴリ\n商品A,https://shop-a.example/1,家電\n,,\n",
        encoding=encoding,
    )
    assert pw.load_targets(path) == [
        pw.Target("商品A", "https://shop-a.example/1", "家電")
    ]


def test_load_targets_rejects_missing_columns(tmp_path: Path) -> None:
    path = tmp_path / "targets.csv"
    path.write_text("商品名,URL\n商品A,https://shop-a.example/1\n", encoding="utf-8")
    with pytest.raises(pw.ConfigError):
        pw.load_targets(path)


def test_collect_prices_skips_failures() -> None:
    targets = [
        pw.Target("成功", "https://shop-a.example/ok", "家電"),
        pw.Target("接続エラー", "https://shop-a.example/down", "家電"),
        pw.Target("価格なし", "https://shop-a.example/noprice", "家電"),
        pw.Target("設定なし", "https://unknown.example/1", "家電"),
    ]
    session = FakeSession(
        {
            "https://shop-a.example/ok": b'<span class="price">1,980\xe5\x86\x86</span>',
            "https://shop-a.example/down": FetchError("接続エラー"),
            "https://shop-a.example/noprice": b"<p>no price</p>",
        }
    )
    records, failures = pw.collect_prices(targets, SITES, session)  # type: ignore[arg-type]

    assert [(r.product, r.price, r.company) for r in records] == [
        ("成功", Decimal(1980), "A社")
    ]
    assert [f.product for f in failures] == ["接続エラー", "価格なし", "設定なし"]


def test_history_roundtrip_uses_latest_before_today(tmp_path: Path) -> None:
    record = pw.PriceRecord(
        "商品A", "家電", "A社", "https://shop-a.example/1", Decimal(1000), "¥1,000"
    )
    older = pw.PriceRecord(
        "商品A", "家電", "A社", "https://shop-a.example/1", Decimal(900), "¥900"
    )
    pw.save_history(
        [older], pw.history_path(tmp_path, date(2026, 12, 1)), date(2026, 12, 1)
    )
    pw.save_history(
        [record], pw.history_path(tmp_path, date(2026, 12, 8)), date(2026, 12, 8)
    )
    pw.save_history(
        [older], pw.history_path(tmp_path, date(2026, 12, 15)), date(2026, 12, 15)
    )

    day, previous = pw.load_previous(tmp_path, date(2026, 12, 15))

    assert day == date(2026, 12, 8)
    assert previous["https://shop-a.example/1"].price == Decimal(1000)


def test_load_previous_without_history(tmp_path: Path) -> None:
    assert pw.load_previous(tmp_path, date(2026, 12, 15)) == (None, {})


def test_format_diff() -> None:
    prev = pw.PreviousPrice(Decimal(1000), "¥1,000")
    assert pw.format_diff(Decimal(1100), prev) == ("¥1,000", "▲ 100", "+10.0%")
    assert pw.format_diff(Decimal(950), prev) == ("¥1,000", "▼ 50", "-5.0%")
    assert pw.format_diff(Decimal(1000), prev) == ("¥1,000", "±0", "0.0%")
    assert pw.format_diff(Decimal(1000), None) == ("—", "新規", "—")


def test_build_report() -> None:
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

    report = pw.build_report(
        records, failures, previous, date(2026, 12, 15), date(2026, 12, 8)
    )

    assert "比較対象: 2026-12-08" in report
    assert "値上げ 1 件 / 値下げ 0 件 / 変化なし 0 件 / 新規 1 件" in report
    assert "| 商品A | A社 | ¥1,100 | ¥1,000 | ▲ 100 | +10.0% |  |" in report
    assert "| 商品A | B社 | ¥1,050 | — | 新規 | — | ◎ |" in report
    assert "| 商品B | https://c.example/1 | HTTP 404 |" in report


def test_build_message_attaches_report(tmp_path: Path) -> None:
    report = tmp_path / "price_report_20261215.md"
    report.write_text("# レポート", encoding="utf-8")
    excel = tmp_path / "price_report_20261215.xlsx"
    excel.write_bytes(b"xlsx")
    settings = pw.MailSettings(
        "me@gmail.com", "secret", ["a@example.com", "b@example.com"]
    )

    message = pw.build_message(settings, "件名", "# レポート", [excel, report])

    assert message["To"] == "a@example.com, b@example.com"
    attachments = list(message.iter_attachments())
    assert [a.get_filename() for a in attachments] == [
        "price_report_20261215.xlsx",
        "price_report_20261215.md",
    ]
    assert attachments[0].get_content_subtype().endswith("spreadsheetml.sheet")


def test_load_mail_settings_reports_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pw, "load_dotenv", lambda *a, **k: None)
    for name in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "PRICE_REPORT_TO"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(pw.ConfigError, match="GMAIL_ADDRESS"):
        pw.load_mail_settings()

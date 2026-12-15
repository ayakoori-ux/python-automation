"""競合サイトの商品価格を取得して前回と比較し、Markdown レポートを Gmail で送る（週次実行用）。

入力:
  - 対象一覧 CSV（商品名・URL・カテゴリ）
  - サイト設定 JSON（ドメインごとの会社名と、価格が載っている場所の CSS セレクタ）
出力:
  - 価格の履歴 CSV:   <data-dir>/history/prices_YYYYMMDD.csv
  - 比較レポート:     <data-dir>/reports/price_report_YYYYMMDD.md と .xlsx（Excel）
  - 上記レポートを Gmail で担当者に送信（Excel と Markdown を添付。--no-email で送信しない）

取得に失敗した URL はスキップしてログに記録し、レポートにも一覧で載せる。
"""

import argparse
import csv
import json
import logging
import os
import re
import smtplib
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from dotenv import load_dotenv

# scripts/ から直接実行したときも lib/ を import できるようにする
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lib.excel_report import Column, Sheet, save_workbook
from lib.polite_http import FetchError, PoliteSession

USER_AGENT = "python-automation-price-watch/1.0"
TARGET_COLUMNS = ("商品名", "URL", "カテゴリ")
HISTORY_COLUMNS = ("取得日", "商品名", "カテゴリ", "会社", "URL", "価格", "価格表示")
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465

logger = logging.getLogger("price_watch")


class ConfigError(Exception):
    """入力ファイルや設定の誤り。"""


@dataclass
class Target:
    product: str
    url: str
    category: str


@dataclass
class SiteConfig:
    company: str
    price_selector: str


@dataclass
class PriceRecord:
    product: str
    category: str
    company: str
    url: str
    price: Decimal
    price_text: str


@dataclass
class Failure:
    product: str
    url: str
    reason: str


@dataclass
class PreviousPrice:
    price: Decimal
    price_text: str


# ---------------------------------------------------------------- 入力


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    """Excel で保存した CSV（UTF-8 BOM 付き / Shift_JIS）も読めるようにする。"""
    for encoding in ("utf-8-sig", "cp932"):
        try:
            with path.open(encoding=encoding, newline="") as f:
                return list(csv.DictReader(f))
        except UnicodeDecodeError:
            continue
    raise ConfigError(f"CSV の文字コードを判別できません: {path}")


def load_targets(path: Path) -> list[Target]:
    if not path.exists():
        raise ConfigError(f"対象一覧 CSV が見つかりません: {path}")
    rows = read_csv_rows(path)
    if rows and not set(TARGET_COLUMNS) <= set(rows[0].keys()):
        raise ConfigError(
            f"対象一覧 CSV の列が足りません。必要な列: {', '.join(TARGET_COLUMNS)}"
        )
    targets = []
    for line_no, row in enumerate(rows, start=2):
        product, url, category = (
            (row.get(col) or "").strip() for col in TARGET_COLUMNS
        )
        if not (product or url or category):
            continue  # 空行
        if not product or not url:
            logger.warning(
                "%s の %d 行目: 商品名か URL が空のためスキップします",
                path.name,
                line_no,
            )
            continue
        targets.append(Target(product, url, category or "未分類"))
    return targets


def load_sites(path: Path) -> dict[str, SiteConfig]:
    if not path.exists():
        raise ConfigError(f"サイト設定が見つかりません: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            host.lower(): SiteConfig(conf["company"], conf["price_selector"])
            for host, conf in raw.items()
        }
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
        raise ConfigError(f"サイト設定の形式が正しくありません: {path} ({e})") from e


# ---------------------------------------------------------------- 価格の取得

PRICE_PATTERN = re.compile(r"\d[\d,]*(?:\.\d+)?")


def parse_price(text: str) -> Decimal | None:
    """'£51.77'、'¥1,980'、'1,980円（税込）' などから数値を取り出す。"""
    match = PRICE_PATTERN.search(text)
    if match is None:
        return None
    try:
        return Decimal(match.group().replace(",", ""))
    except InvalidOperation:
        return None


def site_for(url: str, sites: dict[str, SiteConfig]) -> SiteConfig | None:
    host = (urlsplit(url).hostname or "").lower()
    return sites.get(host) or sites.get(host.removeprefix("www."))


def extract_price(html: bytes, selector: str) -> tuple[Decimal, str] | None:
    element = BeautifulSoup(html, "html.parser").select_one(selector)
    if element is None:
        return None
    text = element.get_text(strip=True)
    price = parse_price(text)
    return (price, text) if price is not None else None


def collect_prices(
    targets: list[Target], sites: dict[str, SiteConfig], session: PoliteSession
) -> tuple[list[PriceRecord], list[Failure]]:
    records: list[PriceRecord] = []
    failures: list[Failure] = []

    def fail(target: Target, reason: str) -> None:
        logger.warning("スキップ: %s (%s) - %s", target.product, target.url, reason)
        failures.append(Failure(target.product, target.url, reason))

    for target in targets:
        site = site_for(target.url, sites)
        if site is None:
            fail(target, "サイト設定にこのドメインがありません")
            continue
        try:
            html = session.fetch(target.url)
        except FetchError as e:
            fail(target, str(e))
            continue
        extracted = extract_price(html, site.price_selector)
        if extracted is None:
            fail(target, f"価格が見つかりません（セレクタ: {site.price_selector}）")
            continue
        price, text = extracted
        logger.info("%s / %s: %s", site.company, target.product, text)
        records.append(
            PriceRecord(
                target.product, target.category, site.company, target.url, price, text
            )
        )
    return records, failures


# ---------------------------------------------------------------- 履歴


def history_path(history_dir: Path, day: date) -> Path:
    return history_dir / f"prices_{day.strftime('%Y%m%d')}.csv"


def save_history(records: list[PriceRecord], path: Path, day: date) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HISTORY_COLUMNS)
        for r in records:
            writer.writerow(
                [
                    day.isoformat(),
                    r.product,
                    r.category,
                    r.company,
                    r.url,
                    r.price,
                    r.price_text,
                ]
            )


def load_previous(
    history_dir: Path, today: date
) -> tuple[date | None, dict[str, PreviousPrice]]:
    """今日より前で最も新しい履歴を読み込み、URL → 価格 の辞書を返す。"""
    candidates = []
    for path in history_dir.glob("prices_*.csv"):
        try:
            day = datetime.strptime(path.stem.removeprefix("prices_"), "%Y%m%d").date()
        except ValueError:
            continue
        if day < today:
            candidates.append((day, path))
    if not candidates:
        return None, {}

    day, path = max(candidates)
    previous = {}
    for row in read_csv_rows(path):
        try:
            previous[row["URL"]] = PreviousPrice(Decimal(row["価格"]), row["価格表示"])
        except (KeyError, InvalidOperation):
            logger.warning("前回の履歴に読めない行があります: %s", path.name)
    logger.info("前回の履歴: %s (%d 件)", path.name, len(previous))
    return day, previous


# ---------------------------------------------------------------- レポート


def escape_md(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def format_diff(
    current: Decimal, previous: PreviousPrice | None
) -> tuple[str, str, str]:
    """(前回価格, 差額, 変化率) の表示用文字列を返す。"""
    if previous is None:
        return "—", "新規", "—"
    diff = current - previous.price
    if diff == 0:
        return previous.price_text, "±0", "0.0%"
    arrow = "▲" if diff > 0 else "▼"
    rate = (diff / previous.price * 100) if previous.price else Decimal(0)
    return previous.price_text, f"{arrow} {abs(diff):,}", f"{rate:+.1f}%"


def price_status(record: PriceRecord, previous: PreviousPrice | None) -> str:
    if previous is None:
        return "新規"
    if record.price > previous.price:
        return "値上げ"
    if record.price < previous.price:
        return "値下げ"
    return "変化なし"


def cheapest_keys(records: list[PriceRecord]) -> set[str]:
    """同じ商品名を複数社が扱っている場合に、最安の会社の URL を返す。"""
    cheapest: dict[str, Decimal] = {}
    companies: dict[str, set[str]] = {}
    for r in records:
        cheapest[r.product] = min(cheapest.get(r.product, r.price), r.price)
        companies.setdefault(r.product, set()).add(r.company)
    return {
        r.url
        for r in records
        if len(companies[r.product]) > 1 and r.price == cheapest[r.product]
    }


def build_report(
    records: list[PriceRecord],
    failures: list[Failure],
    previous: dict[str, PreviousPrice],
    today: date,
    previous_day: date | None,
) -> str:
    statuses = [price_status(r, previous.get(r.url)) for r in records]
    up, down, same, new = (
        statuses.count(s) for s in ("値上げ", "値下げ", "変化なし", "新規")
    )
    cheapest = cheapest_keys(records)

    compared = previous_day.isoformat() if previous_day else "前回データなし（初回）"
    lines = [
        f"# 競合価格比較レポート ({today.isoformat()})",
        "",
        f"- 比較対象: {compared}",
        f"- 取得: 成功 {len(records)} 件 / 失敗 {len(failures)} 件",
        f"- 前回比: 値上げ {up} 件 / 値下げ {down} 件 / 変化なし {same} 件 / 新規 {new} 件",
        "",
    ]

    by_category: dict[str, list[PriceRecord]] = {}
    for r in records:
        by_category.setdefault(r.category, []).append(r)

    for category in sorted(by_category):
        lines += [
            f"## {escape_md(category)}",
            "",
            "| 商品名 | 会社 | 今回 | 前回 | 差額 | 変化率 | 最安 |",
            "| --- | --- | ---: | ---: | ---: | ---: | :---: |",
        ]
        for r in sorted(by_category[category], key=lambda r: (r.product, r.price)):
            prev_text, diff_text, rate_text = format_diff(r.price, previous.get(r.url))
            is_cheapest = r.url in cheapest
            lines.append(
                f"| {escape_md(r.product)} | {escape_md(r.company)} | {escape_md(r.price_text)}"
                f" | {escape_md(prev_text)} | {diff_text} | {rate_text} | {'◎' if is_cheapest else ''} |"
            )
        lines.append("")

    if failures:
        lines += [
            "## 取得に失敗した URL",
            "",
            "| 商品名 | URL | 理由 |",
            "| --- | --- | --- |",
        ]
        for f in failures:
            lines.append(
                f"| {escape_md(f.product)} | {f.url} | {escape_md(f.reason)} |"
            )
        lines.append("")

    return "\n".join(lines)


STATUS_COLORS = {"値上げ": "C00000", "値下げ": "0070C0"}  # 値上げは赤、値下げは青


def build_excel_sheets(
    records: list[PriceRecord],
    failures: list[Failure],
    previous: dict[str, PreviousPrice],
    today: date,
    previous_day: date | None,
) -> list[Sheet]:
    """職場の担当者向けに、Excel で並べ替え・絞り込みできる表を作る。"""
    cheapest = cheapest_keys(records)
    has_decimals = any(r.price != r.price.to_integral_value() for r in records)
    money = "#,##0.00" if has_decimals else "#,##0"

    rows, colors = [], []
    for r in sorted(records, key=lambda r: (r.category, r.product, r.price)):
        prev = previous.get(r.url)
        status = price_status(r, prev)
        diff = r.price - prev.price if prev else None
        rate = diff / prev.price if prev and prev.price else None
        rows.append(
            [
                r.category,
                r.product,
                r.company,
                float(r.price),
                float(prev.price) if prev else None,
                float(diff) if diff is not None else None,
                float(rate) if rate is not None else None,
                status,
                "◎" if r.url in cheapest else "",
                r.url,
            ]
        )
        colors.append(STATUS_COLORS.get(status))

    compared = previous_day.isoformat() if previous_day else "前回データなし（初回）"
    statuses = [row[7] for row in rows]
    summary = "／".join(
        f"{s} {statuses.count(s)} 件" for s in ("値上げ", "値下げ", "変化なし", "新規")
    )
    sheets = [
        Sheet(
            name="価格比較",
            title=f"競合価格比較レポート（{today.isoformat()}）",
            notes=[
                f"比較対象: {compared}",
                f"取得: 成功 {len(records)} 件／失敗 {len(failures)} 件",
                f"前回比: {summary}",
                "見出しの ▼ ボタンで並べ替え・絞り込みができます。",
                "値上げは赤、値下げは青で表示しています。",
            ],
            columns=[
                Column("カテゴリ"),
                Column("商品名"),
                Column("会社"),
                Column("今回価格", width=12, number_format=money),
                Column("前回価格", width=12, number_format=money),
                Column("差額", width=12, number_format=f"+{money};-{money};0"),
                Column("変化率", width=10, number_format="+0.0%;-0.0%;0.0%"),
                Column("前回比", width=10),
                Column("最安", width=8),
                Column("URL", width=50, link=True),
            ],
            rows=rows,
            row_colors=colors,
        )
    ]
    if failures:
        sheets.append(
            Sheet(
                name="取得失敗",
                title="価格を取得できなかった URL",
                notes=["サイトの変更や URL の誤りが考えられます。確認してください。"],
                columns=[
                    Column("商品名"),
                    Column("理由", width=60, wrap=True),
                    Column("URL", width=50, link=True),
                ],
                rows=[[f.product, f.reason, f.url] for f in failures],
            )
        )
    return sheets


# ---------------------------------------------------------------- メール


@dataclass
class MailSettings:
    sender: str
    app_password: str
    recipients: list[str]


def load_mail_settings() -> MailSettings:
    load_dotenv(PROJECT_ROOT / ".env")
    sender = os.getenv("GMAIL_ADDRESS", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
    recipients = [
        a.strip() for a in os.getenv("PRICE_REPORT_TO", "").split(",") if a.strip()
    ]
    missing = [
        name
        for name, value in [
            ("GMAIL_ADDRESS", sender),
            ("GMAIL_APP_PASSWORD", password),
            ("PRICE_REPORT_TO", recipients),
        ]
        if not value
    ]
    if missing:
        raise ConfigError(
            f".env に設定がありません: {', '.join(missing)}（.env.example を参照）"
        )
    return MailSettings(sender, password, recipients)


ATTACHMENT_TYPES = {
    ".md": ("text", "markdown"),
    ".xlsx": ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}


def build_message(
    settings: MailSettings, subject: str, body: str, attachments: list[Path]
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.recipients)
    message.set_content(body)
    for attachment in attachments:
        maintype, subtype = ATTACHMENT_TYPES.get(
            attachment.suffix, ("application", "octet-stream")
        )
        message.add_attachment(
            attachment.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=attachment.name,
        )
    return message


def send_message(settings: MailSettings, message: EmailMessage) -> None:
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.login(settings.sender, settings.app_password)
        smtp.send_message(message)


# ---------------------------------------------------------------- 実行


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--targets",
        type=Path,
        default=PROJECT_ROOT / "config" / "price_targets.csv",
        help="対象一覧 CSV（既定: config/price_targets.csv）",
    )
    parser.add_argument(
        "--sites",
        type=Path,
        default=PROJECT_ROOT / "config" / "price_sites.json",
        help="サイト設定 JSON（既定: config/price_sites.json）",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "price_watch",
        help="履歴とレポートの保存先（既定: data/price_watch）",
    )
    parser.add_argument(
        "--no-email", action="store_true", help="レポートを作るだけでメールは送らない"
    )
    parser.add_argument(
        "--verbose", action="store_true", help="待機時間などの詳細ログを出す"
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    today = date.today()
    history_dir = args.data_dir / "history"
    report_path = (
        args.data_dir / "reports" / f"price_report_{today.strftime('%Y%m%d')}.md"
    )
    excel_path = report_path.with_suffix(".xlsx")

    try:
        targets = load_targets(args.targets)
        sites = load_sites(args.sites)
        # 送信する場合は、時間のかかる取得の前に設定漏れを見つける
        mail_settings = None if args.no_email else load_mail_settings()
    except ConfigError as e:
        logger.error("%s", e)
        sys.exit(1)
    logger.info("対象 %d 件、サイト設定 %d 件", len(targets), len(sites))

    previous_day, previous = load_previous(history_dir, today)
    records, failures = collect_prices(targets, sites, PoliteSession(USER_AGENT))

    save_history(records, history_path(history_dir, today), today)
    report = build_report(records, failures, previous, today, previous_day)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    save_workbook(
        excel_path,
        build_excel_sheets(records, failures, previous, today, previous_day),
    )
    logger.info(
        "レポートを保存しました: %s / %s（成功 %d 件 / 失敗 %d 件）",
        report_path,
        excel_path.name,
        len(records),
        len(failures),
    )

    if mail_settings is None:
        logger.info("--no-email のためメールは送信しません")
        return
    subject = f"【週次】競合価格比較レポート {today.isoformat()}"
    try:
        send_message(
            mail_settings,
            build_message(mail_settings, subject, report, [excel_path, report_path]),
        )
    except (smtplib.SMTPException, OSError) as e:
        logger.error("メール送信に失敗しました: %s", e)
        sys.exit(1)
    logger.info("メールを送信しました: %s", ", ".join(mail_settings.recipients))


if __name__ == "__main__":
    main()

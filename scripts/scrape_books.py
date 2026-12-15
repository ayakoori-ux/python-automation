"""books.toscrape.com から書籍のタイトル・価格・在庫状況を取得し、Markdown と Excel に保存する。

- robots.txt を読み込み、禁止されたパスにはアクセスしない
- リクエストの間に 1〜3 秒のランダムな待機を入れる
- 接続エラーが起きたらログに出力して終了する
"""

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

# scripts/ から直接実行したときも lib/ を import できるようにする
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lib.excel_report import Column, Sheet, save_workbook
from lib.polite_http import FetchError, PoliteSession

BASE_URL = "https://books.toscrape.com/"
USER_AGENT = "python-automation-book-scraper/1.0"

logger = logging.getLogger(__name__)


@dataclass
class Book:
    title: str
    price: str
    availability: str


def parse_books(soup: BeautifulSoup) -> list[Book]:
    books = []
    for article in soup.select("article.product_pod"):
        link = article.select_one("h3 a")
        price = article.select_one("p.price_color")
        availability = article.select_one("p.availability")
        if link is None or price is None or availability is None:
            logger.warning("書籍情報の一部が見つからないためスキップします")
            continue
        books.append(
            Book(
                title=str(link.get("title") or link.get_text(strip=True)),
                price=price.get_text(strip=True),
                availability=availability.get_text(strip=True),
            )
        )
    return books


def next_page_url(soup: BeautifulSoup, current_url: str) -> str | None:
    link = soup.select_one("li.next a")
    if link is None:
        return None
    return urljoin(current_url, str(link["href"]))


def scrape(base_url: str, max_pages: int | None) -> list[Book]:
    client = PoliteSession(USER_AGENT)
    books: list[Book] = []
    url: str | None = base_url
    page = 0
    while url is not None and (max_pages is None or page < max_pages):
        if not client.is_allowed(url):
            logger.warning("robots.txt で禁止されているため終了します: %s", url)
            break
        # サーバーが charset を返さないため、バイト列から BeautifulSoup に判定させる
        soup = BeautifulSoup(client.fetch(url), "html.parser")
        page += 1
        page_books = parse_books(soup)
        logger.info("%d ページ目: %d 冊", page, len(page_books))
        books.extend(page_books)
        url = next_page_url(soup, url)
    return books


def escape_md(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|")


def to_markdown(books: list[Book], source_url: str, today: date) -> str:
    in_stock = sum(1 for b in books if b.availability.lower() == "in stock")
    lines = [
        f"# 書籍一覧 ({today.isoformat()})",
        "",
        f"- 取得元: {source_url}",
        f"- 件数: {len(books)} 冊（在庫あり {in_stock} 冊）",
        "",
        "| No. | タイトル | 価格 | 在庫状況 |",
        "| ---: | --- | ---: | --- |",
    ]
    for i, book in enumerate(books, start=1):
        lines.append(
            f"| {i} | {escape_md(book.title)} | {book.price} | {escape_md(book.availability)} |"
        )
    return "\n".join(lines) + "\n"


def price_value(price: str) -> float | str:
    """'£51.77' → 51.77。数値にできなければ表示のまま返す。"""
    try:
        return float(price.lstrip("£").replace(",", ""))
    except ValueError:
        return price


def to_excel_sheet(books: list[Book], source_url: str, today: date) -> Sheet:
    in_stock = sum(1 for b in books if b.availability.lower() == "in stock")
    return Sheet(
        name="書籍一覧",
        title=f"書籍一覧（{today.isoformat()}）",
        notes=[
            f"取得元: {source_url}",
            f"件数: {len(books)} 冊（在庫あり {in_stock} 冊）",
            "見出しの ▼ ボタンで価格順の並べ替えや絞り込みができます。",
        ],
        columns=[
            Column("No.", width=6),
            Column("タイトル", width=70),
            Column("価格", width=10, number_format='"£"#,##0.00'),
            Column("在庫状況", width=12),
        ],
        rows=[
            [i, b.title, price_value(b.price), b.availability]
            for i, b in enumerate(books, start=1)
        ],
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "books",
        help="Markdown の保存先フォルダ（既定: data/books）",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="取得する最大ページ数（既定: 全ページ）",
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

    try:
        books = scrape(BASE_URL, args.max_pages)
    except FetchError as e:
        logger.error("%s", e)
        sys.exit(1)

    today = date.today()
    output_path = args.output_dir / f"books_{today.strftime('%Y%m%d')}.md"
    excel_path = output_path.with_suffix(".xlsx")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(to_markdown(books, BASE_URL, today), encoding="utf-8")
    save_workbook(excel_path, [to_excel_sheet(books, BASE_URL, today)])
    logger.info(
        "%d 冊を保存しました: %s / %s", len(books), output_path, excel_path.name
    )


if __name__ == "__main__":
    main()

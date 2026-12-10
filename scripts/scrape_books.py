"""books.toscrape.com から書籍のタイトル・価格・在庫状況を取得し、Markdown に保存する。

- robots.txt を読み込み、禁止されたパスにはアクセスしない
- リクエストの間に 1〜3 秒のランダムな待機を入れる
- 接続エラーが起きたらログに出力して終了する
"""

import argparse
import logging
import random
import sys
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://books.toscrape.com/"
USER_AGENT = "python-automation-book-scraper/1.0"
TIMEOUT_SECONDS = 10
WAIT_MIN_SECONDS = 1.0
WAIT_MAX_SECONDS = 3.0

logger = logging.getLogger(__name__)


@dataclass
class Book:
    title: str
    price: str
    availability: str


class ScrapeError(Exception):
    """スクレイピングを続けられないエラー。"""


class PoliteSession:
    """robots.txt の確認と、リクエスト間の待機をまとめて行う HTTP クライアント。"""

    def __init__(self, base_url: str) -> None:
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.robots = RobotFileParser()
        self.has_requested = False
        self._load_robots(urljoin(base_url, "/robots.txt"))

    def _load_robots(self, robots_url: str) -> None:
        logger.info("robots.txt を読み込みます: %s", robots_url)
        response = self._request(robots_url)
        # urllib.robotparser と同じ扱い: 401/403 は全面禁止、その他の 4xx は制限なし
        if response.status_code in (401, 403):
            self.robots.disallow_all = True
            logger.warning(
                "robots.txt へのアクセスが拒否されたため、全パスを禁止として扱います"
            )
        elif 400 <= response.status_code < 500:
            self.robots.allow_all = True
            logger.info(
                "robots.txt が存在しません (HTTP %d)。制限なしとして扱います",
                response.status_code,
            )
        elif response.ok:
            self.robots.parse(response.text.splitlines())
        else:
            raise ScrapeError(
                f"robots.txt を取得できません (HTTP {response.status_code})"
            )

    def _request(self, url: str) -> requests.Response:
        if self.has_requested:
            wait = random.uniform(WAIT_MIN_SECONDS, WAIT_MAX_SECONDS)
            logger.debug("%.1f 秒待機します", wait)
            time.sleep(wait)
        self.has_requested = True
        try:
            return self.session.get(url, timeout=TIMEOUT_SECONDS)
        except requests.exceptions.RequestException as e:
            raise ScrapeError(f"接続エラー: {url} ({e})") from e

    def fetch_html(self, url: str) -> BeautifulSoup | None:
        """robots.txt で許可されていれば取得する。禁止されていれば None を返す。"""
        if not self.robots.can_fetch(USER_AGENT, url):
            logger.warning("robots.txt で禁止されているためスキップします: %s", url)
            return None
        logger.info("取得中: %s", url)
        response = self._request(url)
        if not response.ok:
            raise ScrapeError(f"HTTP {response.status_code}: {url}")
        # サーバーが charset を返さないため、バイト列から BeautifulSoup に判定させる
        return BeautifulSoup(response.content, "html.parser")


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
    client = PoliteSession(base_url)
    books: list[Book] = []
    url: str | None = base_url
    page = 0
    while url is not None and (max_pages is None or page < max_pages):
        soup = client.fetch_html(url)
        if soup is None:
            break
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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data"),
        help="Markdown の保存先フォルダ（既定: data）",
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
    except ScrapeError as e:
        logger.error("%s", e)
        sys.exit(1)

    today = date.today()
    output_path = args.output_dir / f"books_{today.strftime('%Y%m%d')}.md"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(to_markdown(books, BASE_URL, today), encoding="utf-8")
    logger.info("%d 冊を保存しました: %s", len(books), output_path)


if __name__ == "__main__":
    main()

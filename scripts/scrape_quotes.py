"""quotes.toscrape.com/js から名言と著者を Playwright で取得し、Markdown・Excel・スクリーンショットに保存する。

- JavaScript で描画されるページのため、ブラウザで描画を待ってから取得する
- 既定ではブラウザを画面に表示して実行する（--headless で非表示）
- ブラウザは Windows 標準の Microsoft Edge を使う。Playwright が入れる Chromium は
  Windows のスマート アプリ コントロールにブロックされることがあるため（--browser で変更可）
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

from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

# scripts/ から直接実行したときも lib/ を import できるようにする
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lib.excel_report import Column, Sheet, save_workbook

START_URL = "https://quotes.toscrape.com/js/"
USER_AGENT = "python-automation-quote-scraper/1.0"
TIMEOUT_MS = 15_000
WAIT_MIN_SECONDS = 1.0
WAIT_MAX_SECONDS = 3.0

logger = logging.getLogger(__name__)


@dataclass
class Quote:
    text: str
    author: str


class ScrapeError(Exception):
    """スクレイピングを続けられないエラー。"""


class PoliteBrowser:
    """robots.txt の確認と、リクエスト間の待機をまとめて行う。"""

    def __init__(self, context: BrowserContext, page: Page, start_url: str) -> None:
        self.context = context
        self.page = page
        self.robots = RobotFileParser()
        self.has_requested = False
        self._load_robots(urljoin(start_url, "/robots.txt"))

    def _wait(self) -> None:
        if self.has_requested:
            wait = random.uniform(WAIT_MIN_SECONDS, WAIT_MAX_SECONDS)
            logger.debug("%.1f 秒待機します", wait)
            time.sleep(wait)
        self.has_requested = True

    def _load_robots(self, robots_url: str) -> None:
        logger.info("robots.txt を読み込みます: %s", robots_url)
        self._wait()
        try:
            response = self.context.request.get(robots_url, timeout=TIMEOUT_MS)
        except PlaywrightError as e:
            raise ScrapeError(f"接続エラー: {robots_url} ({e.message})") from e
        # urllib.robotparser と同じ扱い: 401/403 は全面禁止、その他の 4xx は制限なし
        if response.status in (401, 403):
            self.robots.disallow_all = True
            logger.warning(
                "robots.txt へのアクセスが拒否されたため、全パスを禁止として扱います"
            )
        elif 400 <= response.status < 500:
            self.robots.allow_all = True
            logger.info(
                "robots.txt が存在しません (HTTP %d)。制限なしとして扱います",
                response.status,
            )
        elif response.ok:
            self.robots.parse(response.text().splitlines())
        else:
            raise ScrapeError(f"robots.txt を取得できません (HTTP {response.status})")

    def open(self, url: str) -> bool:
        """robots.txt で許可されていればページを開き、名言の描画を待つ。禁止なら False。"""
        if not self.robots.can_fetch(USER_AGENT, url):
            logger.warning("robots.txt で禁止されているためスキップします: %s", url)
            return False
        logger.info("取得中: %s", url)
        self._wait()
        try:
            response = self.page.goto(url, timeout=TIMEOUT_MS)
        except PlaywrightError as e:
            raise ScrapeError(f"接続エラー: {url} ({e.message})") from e
        if response is not None and not response.ok:
            raise ScrapeError(f"HTTP {response.status}: {url}")
        try:
            self.page.wait_for_selector("div.quote", timeout=TIMEOUT_MS)
        except PlaywrightError as e:
            raise ScrapeError(f"名言が表示されませんでした: {url}") from e
        return True


def parse_quotes(page: Page) -> list[Quote]:
    quotes = []
    for item in page.locator("div.quote").all():
        text = item.locator("span.text").inner_text().strip()
        author = item.locator("small.author").inner_text().strip()
        quotes.append(Quote(text=text, author=author))
    return quotes


def next_page_url(page: Page) -> str | None:
    link = page.locator("li.next a")
    if link.count() == 0:
        return None
    href = link.first.get_attribute("href")
    return urljoin(page.url, href) if href else None


def scrape(
    start_url: str,
    max_pages: int | None,
    headless: bool,
    screenshot_path: Path,
    browser_channel: str,
) -> list[Quote]:
    quotes: list[Quote] = []
    with sync_playwright() as p:
        channel = None if browser_channel == "chromium" else browser_channel
        browser = p.chromium.launch(headless=headless, channel=channel)
        try:
            context = browser.new_context(user_agent=USER_AGENT)
            page = context.new_page()
            client = PoliteBrowser(context, page, start_url)

            url: str | None = start_url
            page_no = 0
            while url is not None and (max_pages is None or page_no < max_pages):
                if not client.open(url):
                    break
                page_no += 1
                if page_no == 1:
                    page.screenshot(path=screenshot_path, full_page=True)
                    logger.info("スクリーンショットを保存しました: %s", screenshot_path)
                page_quotes = parse_quotes(page)
                logger.info("%d ページ目: %d 件", page_no, len(page_quotes))
                quotes.extend(page_quotes)
                url = next_page_url(page)
        finally:
            browser.close()
    return quotes


def escape_md(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|")


def to_markdown(quotes: list[Quote], source_url: str, today: date) -> str:
    authors = len({q.author for q in quotes})
    lines = [
        f"# 名言一覧 ({today.isoformat()})",
        "",
        f"- 取得元: {source_url}",
        f"- 件数: {len(quotes)} 件（著者 {authors} 人）",
        "",
        "| No. | 名言 | 著者 |",
        "| ---: | --- | --- |",
    ]
    for i, quote in enumerate(quotes, start=1):
        lines.append(f"| {i} | {escape_md(quote.text)} | {escape_md(quote.author)} |")
    return "\n".join(lines) + "\n"


def to_excel_sheet(quotes: list[Quote], source_url: str, today: date) -> Sheet:
    authors = len({q.author for q in quotes})
    return Sheet(
        name="名言一覧",
        title=f"名言一覧（{today.isoformat()}）",
        notes=[
            f"取得元: {source_url}",
            f"件数: {len(quotes)} 件（著者 {authors} 人）",
            "見出しの ▼ ボタンで著者ごとの絞り込みができます。",
        ],
        columns=[
            Column("No.", width=6),
            Column("名言", width=90, wrap=True),
            Column("著者"),
        ],
        rows=[[i, q.text, q.author] for i, q in enumerate(quotes, start=1)],
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "quotes",
        help="Markdown とスクリーンショットの保存先フォルダ（既定: data/quotes）",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="取得する最大ページ数（既定: 全ページ）",
    )
    parser.add_argument(
        "--browser",
        choices=["msedge", "chrome", "chromium"],
        default="msedge",
        help="使うブラウザ（既定: msedge = Windows 標準の Edge）",
    )
    parser.add_argument(
        "--headless", action="store_true", help="ブラウザを表示せずに実行する"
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
    stem = f"quotes_{today.strftime('%Y%m%d')}"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = args.output_dir / f"{stem}.png"
    markdown_path = args.output_dir / f"{stem}.md"
    excel_path = args.output_dir / f"{stem}.xlsx"

    try:
        quotes = scrape(
            START_URL, args.max_pages, args.headless, screenshot_path, args.browser
        )
    except ScrapeError as e:
        logger.error("%s", e)
        sys.exit(1)
    except PlaywrightError as e:
        logger.error("ブラウザの操作でエラーが発生しました: %s", e.message)
        sys.exit(1)

    markdown_path.write_text(to_markdown(quotes, START_URL, today), encoding="utf-8")
    save_workbook(excel_path, [to_excel_sheet(quotes, START_URL, today)])
    logger.info(
        "%d 件を保存しました: %s / %s", len(quotes), markdown_path, excel_path.name
    )


if __name__ == "__main__":
    main()

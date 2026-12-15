"""robots.txt の確認とリクエスト間の待機をまとめて行う HTTP クライアント。"""

import logging
import random
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

logger = logging.getLogger(__name__)


class FetchError(Exception):
    """ページを取得できなかったときのエラー。"""


class PoliteSession:
    """複数サイトに対応した、行儀のよい HTTP クライアント。

    - サイト（スキーム + ホスト）ごとに robots.txt を一度だけ読み込み、禁止パスは取得しない
    - すべてのリクエストの間に wait_range 秒のランダムな待機を入れる
    """

    def __init__(
        self,
        user_agent: str,
        timeout: float = 10.0,
        wait_range: tuple[float, float] = (1.0, 3.0),
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self.wait_range = wait_range
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self._robots: dict[str, RobotFileParser] = {}
        self._has_requested = False

    def _get(self, url: str) -> requests.Response:
        if self._has_requested:
            wait = random.uniform(*self.wait_range)
            logger.debug("%.1f 秒待機します", wait)
            time.sleep(wait)
        self._has_requested = True
        try:
            return self.session.get(url, timeout=self.timeout)
        except requests.exceptions.RequestException as e:
            raise FetchError(f"接続エラー: {url} ({e})") from e

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]

        robots = RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        logger.info("robots.txt を読み込みます: %s", robots_url)
        response = self._get(robots_url)
        # urllib.robotparser と同じ扱い: 401/403 は全面禁止、その他の 4xx は制限なし
        if response.status_code in (401, 403):
            robots.disallow_all = True
            logger.warning(
                "robots.txt へのアクセスが拒否されました。%s は全パス禁止として扱います",
                origin,
            )
        elif 400 <= response.status_code < 500:
            robots.allow_all = True
            logger.info(
                "robots.txt が存在しません (HTTP %d)。制限なしとして扱います",
                response.status_code,
            )
        elif response.ok:
            robots.parse(response.text.splitlines())
        else:
            raise FetchError(
                f"robots.txt を取得できません (HTTP {response.status_code}): {robots_url}"
            )
        self._robots[origin] = robots
        return robots

    def is_allowed(self, url: str) -> bool:
        return self._robots_for(url).can_fetch(self.user_agent, url)

    def fetch(self, url: str) -> bytes:
        """robots.txt で許可されたページを取得して本文を返す。禁止・失敗時は FetchError。"""
        if not self.is_allowed(url):
            raise FetchError(f"robots.txt で禁止されています: {url}")
        logger.info("取得中: %s", url)
        response = self._get(url)
        if not response.ok:
            raise FetchError(f"HTTP {response.status_code}: {url}")
        return response.content

# python-automation

日々の作業を自動化する Python スクリプト集です。

## スクリプト一覧

| スクリプト | やること | 結果の保存先 |
| --- | --- | --- |
| `scripts/scrape_books.py` | 練習用書籍サイト（books.toscrape.com）から書名・価格・在庫状況を集める | `data/books/books_YYYYMMDD.md` |
| `scripts/scrape_quotes.py` | 練習用名言サイト（quotes.toscrape.com/js）から名言と著者を集め、画面を撮影する（Playwright） | `data/quotes/quotes_YYYYMMDD.md` / `.png` |
| `scripts/price_watch.py` | 競合サイトの価格を調べて前回と比べ、レポートを Gmail で送る（週次用） | `data/price_watch/` |

どのスクリプトも robots.txt を守り、アクセスの間に 1〜3 秒あけます。

## 準備（初回だけ）

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium   # scrape_quotes.py を使う場合
```

`Activate.ps1` で「スクリプトの実行が無効」と出る場合は、一度だけ次を実行します。

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## 使い方

```powershell
.venv\Scripts\Activate.ps1          # ターミナルを開くたびに最初に1回
python scripts\scrape_books.py
python scripts\scrape_quotes.py
python scripts\price_watch.py --no-email
```

各スクリプトのオプションは `--help` で確認できます。

### price_watch.py の設定

| ファイル | 内容 |
| --- | --- |
| `config/price_targets.csv` | 調べる商品の一覧（商品名・URL・カテゴリ） |
| `config/price_sites.json` | サイトごとの会社名と、価格が書かれている場所（CSS セレクタ） |
| `.env` | Gmail の送信設定。`.env.example` をコピーして作る（コミットしない） |

## 開発

```powershell
pip install -r requirements-dev.txt
pytest
ruff check . ; ruff format .
```

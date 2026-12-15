# CLAUDE.md

このファイルは、このリポジトリで作業する Claude Code へのガイドです。

## プロジェクト概要

日々の作業を自動化する Python スクリプト集。各スクリプトは単体で実行できる小さなツールとして作る。

## ディレクトリ構成

```
python-automation/
├── scripts/        # 実行するスクリプト（1ファイル = 1タスク）
├── lib/            # スクリプト間で共有する関数
├── config/         # スクリプトの入力設定（対象URL一覧など。git 管理する）
├── tests/          # pytest のテスト
├── data/           # 出力データ（git 管理外）。スクリプトごとにサブフォルダを分ける（data/books/ など）
├── requirements.txt      # 実行に必要なパッケージ
├── requirements-dev.txt  # 開発用（pytest, ruff）
├── README.md             # 人間向けの説明（スクリプトを追加したら一覧を更新）
└── CLAUDE.md
```

## 環境

- OS: Windows 11（パスは `pathlib.Path` を使い、OS 依存の書き方を避ける）
- Python 3.12 以上
- 仮想環境: `.venv`

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

## よく使うコマンド

```powershell
python scripts/<スクリプト名>.py   # スクリプト実行
pytest                              # テスト
ruff check . ; ruff format .        # Lint とフォーマット
```

## コーディング規約

- PEP 8 準拠。フォーマッタ・リンタは ruff を使う
- 関数には型ヒントを付ける
- 各スクリプトは `main()` 関数を持ち、`if __name__ == "__main__": main()` で起動する
- 引数は `argparse` で受け取り、パスやファイル名をハードコードしない
- 既定のパスは実行場所に左右されないよう `PROJECT_ROOT`（プロジェクト直下）を基準にする
- 複数のスクリプトで使う処理は `lib/` にまとめる（例: robots.txt 確認と待機は `lib/polite_http.py`）
- 出力は `print` ではなく `logging` を使う
- ファイルの読み書きは `encoding="utf-8"` を明示する
- コメントと docstring は日本語で書いてよい

## 注意事項

- API キーやパスワードはコードに書かず、`.env` に置いて環境変数から読む（`.env` はコミットしない）
- ファイルを削除・上書きするスクリプトは `--dry-run` オプションを用意する
- 新しい依存パッケージを追加したら `requirements.txt` も更新する

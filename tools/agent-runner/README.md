# jbox-agent (`tools/agent-runner`)

JupyterSandbox のヘッドレス実行・セル粒度セッション操作を行うエージェント向け CLI ツールです。

## ドキュメント

- [API リファレンス](../../docs/agent-lane/api.md) — コマンド仕様・終了コード・`RunResult` スキーマ・3 層キャップ・セッション契約
- [エージェント向け利用ガイド](../../docs/agent-lane/agent-guide.md) — 自律ループ・訂正手順・アンチパターン・実践上の注意
- [MCP クライアント利用ガイド](../../docs/agent-lane/mcp-guide.md) — MCP クライアントへの登録・ジョブ契約・運用上の注意

## インストール / 実行方法

```bash
uv run --project tools/agent-runner jbox-agent --help
```

## 環境変数

- `JBOX_SERVER_BIN`: Rust サーババイナリのパス（未指定時は `src-tauri/target/release/jupyter-sandbox` → PATH の `jupyter-sandbox`）
- `EJS_JUPYTERLITE_DIR`: `jupyterlite/` ビルドディレクトリのパス（未指定時はリポジトリ直下の `jupyterlite/`）
- `JBOX_RUNS_ROOT`: 隔離ワークスペースのルート（既定: `~/.cache/jupyter-sandbox-agent/runs`）
- `JBOX_WORKERS`: バッチ実行の同時実行上限（既定: `1`、`1` 以上の整数）

## バッチ実行

```bash
jbox-agent run path/to/notebook.ipynb --input-file data.csv --browser webkit --timeout 300 --cell-timeout 60
```

- 標準出力: `RunResult` JSON (`schema_version: "1.0"`)
- 標準エラー: 人間向けサマリ

### 終了コード

| ステータス | 終了コード | 説明 |
|---|---:|---|
| `succeeded` | `0` | 全セル正常完了 |
| `cell_error` | `10` | セル実行エラー発生 |
| `timeout` | `11` | 全体またはセルタイムアウト |
| `crash` | `12` | ブラウザ・サーバのクラッシュ |
| `infra_error` | `13` | 入力ファイル・バイナリ不足等の環境エラー |
| `cancelled` | `14` | `cancel` / `SIGTERM` / `Ctrl-C` によるキャンセル完了 |
| (引数エラー) | `2` | `argparse` による CLI 引数エラー |

## ジョブ管理 (`jbox-agent jobs`)

```bash
jbox-agent run path/to/notebook.ipynb --detach --workers 1
jbox-agent jobs list
jbox-agent jobs status <job_id>
jbox-agent jobs result <job_id> --wait --timeout 600
jbox-agent jobs cancel <job_id>
jbox-agent jobs gc --max-age-hours 24
```

## MCP (stdio) サーバ

```bash
uv run --project tools/agent-runner jbox-agent mcp [--workers N]
```

## セッション操作

```bash
jbox-agent session start notebook.ipynb
jbox-agent session get-cells <session_id>
jbox-agent session set-cell <session_id> --index 0 --source "x = 42"
jbox-agent session run-cell <session_id> --index 0
jbox-agent session exec <session_id> --code "print(x)"
jbox-agent session close <session_id> --publish-to ./out
jbox-agent session list
jbox-agent session gc
```

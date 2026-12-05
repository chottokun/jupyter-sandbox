# エージェント連携レーン API リファレンス (`jbox-agent`)

本書は、JupyterSandbox のヘッドレス実行およびセル粒度セッション操作を提供する CLI ツール `jbox-agent`（`tools/agent-runner`）の公式 API リファレンスです。

---

## 1. 概要

`jbox-agent` は、JupyterSandbox と同じ Rust サーバ（`EJS_SERVER_ONLY=1`）および Pyodide カーネルをヘッドレスブラウザ（Playwright WebKit / Chromium）上で駆動し、エージェントがノートブックを自動実行・検証・訂正するための JSON ベース CLI を提供します。

### 提供する 2 つの実行形態
1. **バッチ実行 (`jbox-agent run`)**: 1 ノートブックを隔離環境で先頭から一括実行し、構造化結果（`RunResult` JSON）と成果物（実行済み `.ipynb`、生成ファイル、画像、ログ）を返して即座に環境を破棄します。
2. **セル粒度セッション操作 (`jbox-agent session *`)**: カーネル状態・MEMFS ファイルを保持した専用デーモンを起動し、セル一覧取得・ソース差し替え・単一セル実行・任意コード実行・保存を反復できます。

### 隔離の原則
- **原本不干渉**: 入力 `.ipynb` および `--input-file` はすべて隔離領域 `<runs_root>/<id>/data/notebooks/` へコピーしてから実行します。原本ファイルへは一切書き込みません。
- **通信遮断（STRICT）**: Rust サーバの厳格 CSP に加え、Playwright の `context.route("**/*")` でローカルサーバ（`http://127.0.0.1:<port>/*`）、`blob:`、`data:`、`about:blank` 以外の外部リクエストをすべて `abort()` します。`popup` ウィンドウも即座に閉じます。
- **使い捨て環境**: Run / Session ごとに独立した `EJS_DATA_DIR`（`EJS_NO_SEED=1` で初期サンプル配置を抑止）・ブラウザコンテキスト・一時ポートを使用し、終了時にブラウザ・サーバを確実に回収します。

---

## 2. 起動方法と前提

### 前提条件
- `uv` が利用可能であること（`tools/agent-runner` 内に独立した `pyproject.toml` と `uv.lock` を持ちます）。
- Rust サーババイナリ（`jupyter-sandbox`）と JupyterLite ビルド済みディレクトリ（`jupyterlite/`）が存在すること。

#### サーババイナリ・アセットの解決順
1. **Rust サーババイナリ**:
   1. 環境変数 `JBOX_SERVER_BIN`
   2. リポジトリ内の `src-tauri/target/release/jupyter-sandbox`
   3. `PATH` 上の `jupyter-sandbox`
2. **JupyterLite ディレクトリ**:
   1. 環境変数 `EJS_JUPYTERLITE_DIR`
   2. リポジトリ直下の `jupyterlite/`
3. **実行ルート (`runs_root`)**:
   1. 環境変数 `JBOX_RUNS_ROOT`
   2. 既定値 `~/.cache/jupyter-sandbox-agent/runs`
4. **ブラウザエンジン**: `--browser webkit`（既定）または `--browser chromium`

### 基本コマンド例

```bash
# 機能・パッケージ・上限値の確認
uv run --project tools/agent-runner jbox-agent capabilities

# バッチ実行
uv run --project tools/agent-runner jbox-agent run path/to/notebook.ipynb \
  --input-file data.csv \
  --browser webkit \
  --timeout 300 \
  --cell-timeout 60
```

---

## 3. コマンドリファレンス

すべてのコマンドは機械可読な JSON を **標準出力（stdout）** へ出力します。`run` コマンドの人間向けサマリ行のみ **標準エラー（stderr）** へ出力されます。

### 3.1 `jbox-agent run`

ノートブックを隔離環境で一括実行し、`RunResult` JSON（`schema_version: "1.0"`）を出力します。

```text
jbox-agent run <notebook> [--input-file INPUT_FILE ...] [--out OUT]
               [--timeout TIMEOUT] [--cell-timeout CELL_TIMEOUT]
               [--browser {webkit,chromium}]
               [--stop-on-error | --continue-on-error]
               [--publish-to PUBLISH_TO]
```

| 引数 / オプション | 型 | 既定値 | 説明 |
|---|---|---|---|
| `notebook` | 位置引数（Path） | 必須 | 入力 `.ipynb` ファイルパス（読み取り専用でステージング） |
| `--input-file` | Path（複数指定可） | `[]` | `data/notebooks/` へ追加配置するデータファイルまたはディレクトリ |
| `--out` | Path | `<runs_root>/<run_id>/artifacts/` | 成果物（`run_result.json`, `executed/`, `files/`, `outputs/`, `logs/`）の出力先 |
| `--timeout` | float（秒） | `300.0` | 全体タイムアウト |
| `--cell-timeout` | float（秒） | `60.0` | セル単位の実行タイムアウト |
| `--browser` | `webkit \| chromium` | `webkit` | 使用するヘッドレスブラウザエンジン |
| `--stop-on-error` | フラグ | `True`（既定） | セルエラー発生時に後続セルを `skipped` として中断 |
| `--continue-on-error` | フラグ | `False` | セルエラー発生後も後続セルの実行を継続 |
| `--publish-to` | Path | なし | `status == "succeeded"` のときのみ、実行済み `.ipynb` と生成ファイルを指定ディレクトリへ非破壊コピー |

### 3.2 `jbox-agent capabilities`

JupyterLite の `jupyter-lite.json` からプリロード設定を読み取り、各上限値の既定値とともに JSON で返します。

```text
jbox-agent capabilities
```

- 終了コード: `0`
- 主な返却フィールド: `schema_version`, `server_bin`, `jupyterlite_dir`, `environment`（`pyodide_version`, `preloaded_pyodide_packages`, `preloaded_piplite_packages`）, `limits`（タイムアウト・3 層キャップの各バイト上限）。

### 3.3 `jbox-agent session`

#### `session start`
```text
jbox-agent session start <notebook> [--input-file INPUT_FILE ...]
                         [--browser {webkit,chromium}]
                         [--idle-ttl IDLE_TTL] [--absolute-ttl ABSOLUTE_TTL]
```
| 引数 / オプション | 既定値 | 説明 |
|---|---|---|
| `notebook` | 必須 | 入力 `.ipynb` パス |
| `--input-file` | `[]` | 追加ステージングファイル（複数指定可） |
| `--browser` | `webkit` | ヘッドレスブラウザエンジン |
| `--idle-ttl` | `900.0`（15 分） | 最終リクエストからの無通信タイムアウト秒数 |
| `--absolute-ttl` | `3600.0`（60 分） | セッション開始からの最大寿命秒数 |

- 出力 JSON: `{"session_id": "...", "socket": "...", "artifacts_dir": "..."}`

#### セッション操作サブコマンド一覧

| サブコマンド | 引数 / オプション | 説明 |
|---|---|---|
| `session get-cells <session_id>` | `session_id` | 現在のセル一覧 `[{index, id, type, source}]` を返す |
| `session set-cell <session_id>` | `--index N`, (`--source STR` \| `--source-file PATH`) | 指定インデックスのセルソースを差し替える |
| `session run-cell <session_id>` | `--index N` | 指定セルを実行し、RunResult のセル形式（第 3 層キャップ適用済み）を返す |
| `session exec <session_id>` | (`--code STR` \| `--code-file PATH`) | セル配列を変更せず任意 Python コードを実行し、セル形式で返す |
| `session run-all <session_id>` | `session_id` | 全コードセルを先頭から実行し、セル結果の配列を返す |
| `session save <session_id>` | `session_id` | `syncNow`（MEMFS→Host 同期）と `save`（`.ipynb` 保存）を実行する |
| `session status <session_id>` | `session_id` | PID・経過時間・`server_alive` 等の稼働状態を返す |
| `session close <session_id>` | `[--publish-to DIR]` | `syncNow` + `save` + 成果物確定（`session_result.json`）後にデーモンを終了 |
| `session list` | なし | `session.json` を走査し、応答可能な生存セッションのみ一覧で返す |
| `session gc` | `[--max-age-hours 24.0]` | 応答しないセッションの残骸回収と、古い実行ディレクトリの削除を行う |

---

## 4. 終了コード

`argparse` の引数エラー（終了コード `2`）との衝突を避けるため、実行結果の終了コードは以下の通り割り当てられています。

| `status` | 終了コード | 意味 |
|---|---:|---|
| `succeeded` | `0` | 全セル正常完了（`capabilities` / 正常な `session` 操作も `0`） |
| `cell_error` | `10` | Python セル内で例外が発生 |
| `timeout` | `11` | 全体タイムアウトまたはセルタイムアウトに到達（ブラウザ・サーバは強制終了） |
| `crash` | `12` | 実行中のブラウザまたはサーバの異常終了・ブリッジ通信失敗 |
| `infra_error` | `13` | 入力ファイル不在、バイナリ/`jupyterlite` 未検出、セッション RPC エラー等の環境・基盤エラー |

---

## 5. `RunResult` スキーマ（`schema_version: "1.0"`）

`jbox-agent run` が標準出力および `artifacts/run_result.json` に出力する JSON スキーマです。

### トップレベルフィールド

| フィールド | 型 | 説明 |
|---|---|---|
| `schema_version` | `string` | `"1.0"` 固定 |
| `run_id` | `string` | 一意な実行 ID（例: `run_20261205_095900_a1b2c3`） |
| `status` | `string` | `"succeeded" \| "cell_error" \| "timeout" \| "crash" \| "infra_error"` |
| `error_message` | `string`（任意） | `timeout` / `crash` / `infra_error` 時の詳細メッセージ（正常時は省略） |
| `timing` | `object` | `{started_at, finished_at, preload_ms, execution_ms, sync_ms, total_ms}` |
| `environment` | `object` | `{pyodide_version, preloaded_pyodide_packages, preloaded_piplite_packages, browser_engine}` |
| `notebook` | `object` | `{input_path, executed_path, executed_sha256, nbformat, nbformat_minor}`。`executed_path` は実行済み `.ipynb` の**絶対パス**（未生成時は `null`） |
| `summary` | `object` | `{total_cells, code_cells, executed_cells, failed_cells, generated_files_count, any_output_truncated}` |
| `cells` | `array` | コードセルごとの実行結果（後述） |
| `artifacts` | `array` | スナップショット差分で検出された生成・変更ファイル一覧（後述） |
| `warnings` | `array<string>`（任意） | MEMFS 同期対象外ファイルや第 2 層切り詰め等の警告（発生時のみ付与） |
| `published_paths` | `array<string>`（任意） | `--publish-to` 指定時のコピー先パス一覧（コピー発生時のみ付与） |
| `policy_audit` | `object` | `{strict_enforced, blocked_requests_count, blocked_requests}` |

### `cells[]` 要素

| フィールド | 型 | 説明 |
|---|---|---|
| `index` | `integer` | ノートブック内の 0 始まりセル番号 |
| `cell_id` | `string` | セル ID |
| `cell_type` | `string` | `"code"` |
| `execution_count` | `integer \| null` | IPython の実行番号（`skipped` 時は `null`） |
| `status` | `string` | `"ok" \| "error" \| "skipped"` |
| `duration_ms` | `integer` | セル実行時間（ms） |
| `stdout` / `stderr` | `object` | `{text, bytes_total, bytes_returned, truncated, truncation_layer, full_artifact_ref}`。`truncation_layer` は `null \| "kernel" \| "api"` |
| `rich_outputs` | `array` | `[{output_type, mime_types, text_plain, artifact_refs, size_bytes, truncated}]` |
| `error` | `object \| null` | `{ename, evalue, traceback_raw, traceback_clean}` |

- **`error.ename` の正規化**: Pyodide カーネルが返す `"<class ZeroDivisionError>"` や `"<class 'pkg.MyError'>"` 形式から内側のクラス名（例: `"ZeroDivisionError"`, `"pkg.MyError"`）を取り出して `ename` に格納します。元の表記は `traceback_raw`（行配列）に保持され、`traceback_clean` は ANSI エスケープシーケンス（`\x1b[...`）を除去した単一文字列です。

### `artifacts[]` 要素

| フィールド | 型 | 説明 |
|---|---|---|
| `kind` | `string` | `"generated_file"` |
| `relative_path` | `string` | `notebooks/` からの相対パス |
| `artifact_path` | `string` | `"artifacts/files/<relative_path>"` |
| `size_bytes` | `integer` | ファイルサイズ（バイト） |
| `sha256` | `string` | SHA-256 ハッシュ |
| `mime_type` | `string` | 推定 MIME タイプ（不明時は `application/octet-stream`） |
| `change_type` | `string` | `"created" \| "modified"` |

### `policy_audit`

| フィールド | 型 | 説明 |
|---|---|---|
| `strict_enforced` | `boolean` | `true` |
| `blocked_requests_count` | `integer` | 遮断された外部リクエスト件数（URL 重複排除後） |
| `blocked_requests` | `array` | `[{url, resource_type, source}]` |

`blocked_requests` は以下の **2 経路** で捕捉され、同一 URL の二重計上は行われません。
1. **`source: "route"`**: Playwright の `context.route("**/*")` で許可リスト外リクエストを `abort()` して記録。
2. **`source: "csp"`**: WebKit 等で CSP `connect-src` 拒否が `route` に到達しない場合、`page` の `console`（`type == "error"`）に出力される `Refused to ... <URL> because ... Content Security Policy` メッセージから URL を抽出して記録。

---

## 6. セッション契約（UDS + NDJSON デーモン）

- **プロセス分離**: `session start` は `start_new_session=True` で 1 セッション専用の常駐デーモンをデタッチ起動します。
- **通信チャネル**: `AF_UNIX` の `sun_path` 108 バイト上限を回避するため、`$XDG_RUNTIME_DIR/jbox-agent/<session_id>.sock`（未設定時は `/tmp/jbox-agent-<uid>/<session_id>.sock`）にソケットを作成します（ディレクトリ権限 `0700`、ソケット権限 `0600`）。リクエスト・応答は 1 行 1 JSON の NDJSON（`{id, method, params}`）で、デーモン内の `asyncio.Lock` により逐次実行されます。
- **TTL（二段タイムアウト）**:
  - **アイドル TTL**: 既定 `900.0` 秒（15 分）
  - **絶対 TTL**: 既定 `3600.0` 秒（60 分）
  - いずれかを超過するとデーモンが自動的に `syncNow` + `save` + 成果物確定を行い終了します。
- **終了・回収**:
  - `session close`（および TTL 満了）時は `syncNow` → `save` → 第 2 層キャップ検査 → スナップショット差分抽出 → `artifacts/session_result.json` 出力を行います。`--publish-to <dir>` 指定時は、同名既存ファイルを上書きしない衝突回避名（`<name>.<session_id><ext>`）で非破壊コピーします。
  - 異常終了等で残ったソケット・`session.json`・孤立プロセスは `session gc` で回収できます（既定で 24 時間超の古い実行ディレクトリも削除）。

---

## 7. 上限と切り詰め（3 層キャップ）

巨大出力によるカーネル停滞・`.ipynb` 肥大化・LLM コンテキスト溢れを防ぐため、3 層の上限を設けています。

| レイヤー | 対象 | 既定上限 | 超過時の挙動 |
|---|---|---|---|
| **第 1 層: カーネル側** | `sys.stdout` / `sys.stderr` | `stdout`: **512 KiB**（524,288 B）<br>`stderr`: **256 KiB**（262,144 B）<br>（1 セルあたり） | 超過分をカーネル側で破棄し、セル終了時に `\n... [truncated: per-cell {stream} limit {limit} bytes exceeded; {N} bytes dropped]\n` を 1 回出力。8 KiB または 50 ms ごとにフラッシュ間引き。 |
| **第 2 層: `.ipynb` 永続化** | 実行済み `.ipynb` | 単一出力: **5 MiB**（5,242,880 B）<br>`.ipynb` 全体: **20 MiB**（20,971,520 B） | `artifacts/executed/<name>.ipynb` 保存時に検査し、超過した出力をプレースホルダテキストへ置換して `warnings` に記録（`truncation_layer: "notebook"`）。 |
| **第 3 層: API JSON 応答** | `RunResult` / `session` 応答 | セルあたり: **16 KiB**（先頭 8 KiB + 末尾 8 KiB）<br>Run 全体: **64 KiB** | JSON 上では切り詰め（`truncated: true`, `truncation_layer: "api"`）とし、全文を `artifacts/logs/cell_XX_{stdout\|stderr}.txt` へ保存して `full_artifact_ref` にパスを記載。 |

- **画像出力の扱い**: `image/png` および `image/svg+xml` は JSON に生データを埋め込まず、`artifacts/outputs/cell_XX_out_YY.{png|svg}` へ書き出します。JSON の `rich_outputs[]` には `artifact_refs` と `text/plain` 抜粋（上限 4 KiB）のみを含めます。

---

## 8. 環境変数一覧

| 変数名 | 設定主体 | 用途 |
|---|---|---|
| `JBOX_SERVER_BIN` | 利用者 / 呼び出し側 | Rust サーババイナリの明示パス |
| `EJS_JUPYTERLITE_DIR` | 利用者 / 呼び出し側 | `jupyterlite/` ビルドディレクトリの明示パス（Runner からサーバへも引き継がれる） |
| `JBOX_RUNS_ROOT` | 利用者 / 呼び出し側 | 隔離ワークスペース・実行履歴のルートディレクトリ（既定: `~/.cache/jupyter-sandbox-agent/runs`） |
| `EJS_SERVER_ONLY` | Runner が自動設定 (`1`) | ウィンドウを開かずローカル HTTP サーバモードで起動 |
| `EJS_DATA_DIR` | Runner が自動設定 | `<runs_root>/<id>/data` を隔離データディレクトリとして指定 |
| `EJS_NO_SEED` | Runner が自動設定 (`1`) | 隔離起動時の初期サンプルノートブック自動配置を抑止 |

---

## 9. 成果物レイアウト

`<runs_root>`（既定 `~/.cache/jupyter-sandbox-agent/runs`）配下のディレクトリ構成は以下の通りです。

```text
<runs_root>/
  └── <run_id | session_id>/
        ├── server.log                    # Rust サーバの標準出力・標準エラーログ
        ├── daemon.log                    # セッションデーモンのログ（session 時のみ）
        ├── session.json                  # セッションメタデータ（session 生存中）
        ├── data/                         # EJS_DATA_DIR
        │     ├── logs/                   # サーバ内部ログ
        │     └── notebooks/              # 隔離ワークスペース（入力コピー＋生成ファイル）
        └── artifacts/                    # --out 指定時は指定先ディレクトリ
              ├── run_result.json         # バッチ実行の RunResult JSON（run 時）
              ├── session_result.json     # セッション終了時のサマリ JSON（close 時）
              ├── executed/
              │     └── <notebook>.ipynb  # 第 2 層キャップ適用済みの実行済みノートブック
              ├── outputs/
              │     └── cell_XX_out_YY.png|svg  # 抽出された画像出力
              ├── logs/
              │     └── cell_XX_stdout|stderr.txt  # 第 3 層超過時の全文ログ
              └── files/
                    └── <generated...>    # スナップショット差分で収集された生成・変更ファイル
```

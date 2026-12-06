# エージェント連携レーン利用ガイド

本書は、JupyterSandbox のエージェント連携レーン（`jbox-agent`）を使って、ノートブックの**生成→実行→検証**および**利用者ノートブックの訂正**を自律的に行う AI エージェント向けの運用ガイドです。

詳細なコマンド引数・JSON スキーマ・上限値は [api.md](./api.md) を参照してください。MCP クライアントへの登録方法とジョブ契約の実用面は [mcp-guide.md](./mcp-guide.md) を参照してください。

---

## 1. 基本ループ（生成・実行・検証）

新規ノートブックを作成して検証する基本ワークフローは次の通りです。

1. **利用可能環境の確認（初回）**:
   ```bash
   uv run --project tools/agent-runner jbox-agent capabilities
   ```
   `environment.preloaded_pyodide_packages` と `environment.preloaded_piplite_packages` を確認し、同梱されているパッケージの範囲でコードを書きます。
2. **ノートブック草案の生成**:
   一時作業ファイル等として `.ipynb` を生成します。
3. **隔離環境での一括実行 (`jbox-agent run`)**:
   ```bash
   uv run --project tools/agent-runner jbox-agent run draft.ipynb --input-file data.csv --out ./out
   ```
4. **`RunResult` JSON の判定**:
   標準出力（または `./out/run_result.json`）の `status`、`summary`、`cells[]` を確認します。
   - 失敗セルがあれば `cells[i].error` を見て該当セルのみ修正し、再度 `jbox-agent run` を実行します。
5. **成果物の受け取り**:
   - 実行済みノートブック: `notebook.executed_path`（絶対パス）
   - 生成ファイル（CSV / Excel 等）: `artifacts[].artifact_path`（`artifacts/files/` 配下）
   - グラフ画像（PNG / SVG）: `cells[].rich_outputs[].artifact_refs`（`artifacts/outputs/` 配下）

---

## 2. 結果の読み方と次アクション

### `status` ごとの判断表

| `status` | 終了コード | 意味 | 次に取るべきアクション |
|---|---:|---|---|
| `succeeded` | `0` | 全セル正常完了 | `artifacts` と `executed_path` を回収して完了報告。`policy_audit.blocked_requests_count == 0` も確認する。 |
| `cell_error` | `10` | Python セルで例外発生 | `cells[]` から `status == "error"` のセルを探し、`error.ename`・`error.evalue`・`error.traceback_clean` を読んでコードを修正し再実行する。 |
| `timeout` | `11` | 全体またはセルの制限時間超過 | 無限ループや過大な計算量を疑う。セルを分割するか処理量を減らし、必要なら `--cell-timeout` / `--timeout` を調整する。 |
| `crash` | `12` | ブラウザまたはサーバの異常終了 | **盲目的にリトライしない**。`error_message` と `<runs_root>/<run_id>/server.log` を確認し、OOM やメモリ過剰消費があればコードを軽量化する。 |
| `infra_error` | `13` | 入力パス不在・バイナリ未検出等 | **盲目的にリトライしない**。`error_message` を読み、入力ファイルパスや `JBOX_SERVER_BIN` / `EJS_JUPYTERLITE_DIR` の設定を修正する。 |

### エラー・切り詰め出力の読み方
- **トレースバック**: 通常の解析には ANSI エスケープが除去された `error.traceback_clean` を使います。生のエスケープ付き行配列が必要な場合のみ `error.traceback_raw` を参照します。
- **切り詰め時の全文取得**: `cells[i].stdout.truncated`（または `stderr.truncated`）が `true` で `truncation_layer == "api"` の場合、インライン `text` は先頭 8 KiB + 末尾 8 KiB に要約されています。全文が必要なら `full_artifact_ref`（例: `artifacts/logs/cell_00_stdout.txt`）をファイルとして読み取ってください。
- **`truncation_layer == "kernel"` の場合**: カーネル側の上限（stdout 512 KiB / stderr 256 KiB）を超過してカーネル内で破棄されています。ログ全文は存在しないため、コード側の `print` 量を減らしてください。

---

## 3. 利用者ノートブックの訂正手順（セッション操作）

利用者が作成した既存ノートブックを訂正する場合は、**「原本不干渉」** と **「直したセルから先の再実行」** のため、セッション API を使います。

> [!IMPORTANT]
> 原本の `.ipynb` ファイルを直接編集・上書きしてはいけません。`session start` は原本のコピーを隔離ディレクトリへ配置して開くため、実行前後の原本ファイルの SHA-256 が完全に不変であることが保証されます。

1. **セッション開始**:
   ```bash
   uv run --project tools/agent-runner jbox-agent session start /path/to/user_notebook.ipynb --input-file /path/to/data.csv
   ```
   返却 JSON から `session_id` を控えます。
2. **現状確認・エラー特定**:
   - `session get-cells <session_id>` でセル一覧（`index`, `type`, `source`）を取得します。
   - `session run-all <session_id>` を実行し、どの `index` のセルでエラーが出るか特定します。
3. **該当セルの訂正と部分再実行**:
   - `session set-cell <session_id> --index <N> --source-file fixed_cell.py` で問題のセルだけを差し替えます。
   - `session run-cell <session_id> --index <N>` を実行し、続けて `<N+1>`, `<N+2>` ... と後続セルを順に再実行します（前半セルで読み込んだ変数や DataFrame はカーネル上に保持されたままになります）。
4. **アドホック検査 (`session exec`)**:
   - 変数の型・件数・状態だけを確認したい場合は、ノートブックのセル配列を汚さずに `session exec <session_id> --code "print(df.shape, df.dtypes)"` を実行します。
5. **確定と非破壊返却 (`session close`)**:
   ```bash
   uv run --project tools/agent-runner jbox-agent session close <session_id> --publish-to /path/to/output_dir
   ```
   `--publish-to` により、同名ファイルが既に存在する場合でも上書きせず `<name>.<session_id><ext>` として安全に配置されます。

---

## 4. やってはいけないこと（アンチパターン）

1. **原本ノートブックや利用者データディレクトリへの直接書き込み**
   - 必ず `run` または `session start` に渡して隔離コピー上で実行・訂正し、返却時のみ `--publish-to`（または `artifacts/executed/` の提示）を使います。
2. **外部ネットワーク通信を前提としたコードの生成**
   - `pyfetch` や `urllib`、オンライン `pip install` 等の外部通信は STRICT ポリシーによりすべて遮断され、`policy_audit.blocked_requests` に記録されます。必要な外部データはエージェント側で事前取得し `--input-file` で渡してください。
3. **巨大な出力を `print()` で流すこと**
   - カーネル側（512 KiB / 256 KiB）および API 側（16 KiB / 64 KiB）で切り詰められます。大量の集計結果や一覧データは CSV / Excel / JSON ファイルとして書き出し、`artifacts/files/` 経由で受け取ってください。
4. **セッションを開いたまま放置すること**
   - ブラウザ＋Pyodide は 1 セッションあたり数百 MB のメモリを消費します。作業完了時は必ず `session close` を呼び出してください（`--idle-ttl` / `--absolute-ttl` と `session gc` は異常時の安全網であり、通常の終了手段ではありません）。
5. **`crash` や `infra_error` に対する盲目的なリトライ**
   - 同じ条件で再実行しても同じ基盤エラーや OOM を繰り返します。必ず `error_message` と `server.log` を確認して原因を取り除いてから再実行してください。

---

## 5. 実践上の注意

- **セルは小さく保つ**: セル単位タイムアウト（既定 60 秒）が適用されるため、重い処理や長いパイプラインは適切な粒度で複数セルに分割してください。
- **日本語グラフは追加設定なしで描ける**: プリロード時に `japanize-noto-sans-jp` と `matplotlib.rcParams["axes.unicode_minus"] = False` が自動設定されます。フォント設定用のボイラープレートを自前で書く必要はありません。
- **利用可能パッケージは `capabilities` で確認する**: Pyodide（WASM）環境では C 拡張を含む未移植パッケージは動作しません。実装前に必ず `jbox-agent capabilities` で利用可能パッケージ一覧を確認してください。
- **実行モデルの違いを意識する**: `jbox-agent run` は毎回クリーンな使い捨てカーネル（ステートレス）で実行されます。前回のセル実行状態を引き継いで反復修正したい場合のみ `jbox-agent session` を使ってください。
- **サブディレクトリ・20 MB 超ファイルに注意**: MEMFS 自動同期は作業ディレクトリ直下の 20 MB 以下のファイルを対象とします。サブディレクトリに出力すると同期対象外となり `warnings` に記録されるため、生成ファイルはカレントディレクトリ直下へ出力してください。

---

## 6. MCP からの非同期ジョブワークフロー

MCP クライアントへの登録方法は [mcp-guide.md](./mcp-guide.md) を参照してください。

MCP (stdio) 経由でノートブックを実行する場合は、以下の非同期ジョブフローを基本とします（既定では `workers=1` の FIFO キューで直列実行されます）。

1. **環境確認**: `sandbox_list_capabilities()` を呼び出し、同梱パッケージと `queue.effective_workers`・`running_count` / `queued_count` を確認します。
2. **ジョブ投入**: `sandbox_run_notebook(notebook_path="/path/to/notebook.ipynb", ...)` を呼び出し、即座に `job_id` を受け取ります（`wait_sec=0` が既定）。
3. **完了待機（ロングポーリング）**: `sandbox_get_job_status(job_id=..., wait_sec=15)` を呼び出して完了を待ちます。`status == "queued"` で順番待ちしている場合も、重複投入せず同じ `job_id` で待機してください。不要になった場合は `sandbox_cancel_job(job_id=...)` で取り消せます。
4. **結果取得**: `is_terminal == true` になったら `sandbox_get_job_result(job_id=...)` で完全な `RunResult` JSON を取得します。
5. **成果物読取 (`sandbox_read_artifact`)**:
   - **グラフ画像（PNG/JPEG/WebP/GIF）**: `sandbox_read_artifact(job_id, "artifacts/outputs/cell_01_out_00.png")` を呼ぶと `ImageContent` として直接画像を視覚確認できます。
   - **巨大ログ・CSV**: 128 KiB を超えるテキストは `truncated: true` と `next_offset_bytes` が返ります。`offset_bytes=next_offset_bytes` を指定して段階的に読み取ってください。

### キュー・並列実行時の追加アンチパターン
- **キュー待ち中に同じノートブックを重複投入しない**: `queued` 応答は正常な待機状態です。再投入すると二重実行でキューを圧迫します。
- **CLI セッションとバッチ実行の併用時のメモリ注意**: `jbox-agent session *` は `workers` 制限の対象外です。バッチ実行とセッションを同時に動かすとそれぞれのブラウザ＋Pyodide がメモリを消費するため、不要になったセッションは必ず `jbox-agent session close` で終了してください。

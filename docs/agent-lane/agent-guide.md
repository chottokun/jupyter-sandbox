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
   `environment.preloaded_pyodide_packages` と `environment.preloaded_piplite_packages` で**プリロード済み**パッケージを確認できます。その他の同梱オフライン wheel（`seaborn`, `python-docx`, `python-pptx`, `pypdf`, `reportlab`, `xlsxwriter` 等、`await piplite.install(...)` で導入可能）や Pyodide 標準同梱パッケージ（`scipy`, `scikit-learn`, `pillow` 等）は [bundled-packages.md](../references/bundled-packages.md) を参照し、同梱されているパッケージの範囲でコードを書きます。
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
   - 生成ファイル（CSV / Excel 等）: `artifacts[].artifact_path`（論理パス `"artifacts/files/..."`。`--out ./out` 指定時は `./out/files/...` に実体が出力されます）
   - グラフ画像（PNG / SVG）: `cells[].rich_outputs[].artifact_refs`（MIME タイプをキーとするオブジェクト、例: `{"image/png": "artifacts/outputs/cell_01_out_00.png"}`。`--out ./out` 指定時は `./out/outputs/...` に実体が出力されます）

---

## 2. 結果の読み方と次アクション

### `status` ごとの判断表

| `status` | 終了コード | 意味 | 次に取るべきアクション |
|---|---:|---|---|
| `succeeded` | `0` | 全セル正常完了 | `artifacts` と `executed_path` を回収して完了報告。`policy_audit.blocked_requests_count == 0` も確認する。 |
| `cell_error` | `10` | Python セルで例外発生 | `cells[]` から `status == "error"` のセルを探し、`error.ename`・`error.evalue`・`error.traceback_clean` を読んでコードを修正し再実行する。 |
| `timeout` | `11` | 全体またはセルの制限時間超過 | `error_message` や `cells[]` の `status == "timeout"`（`error.ename == "CellTimeoutError"`）でタイムアウトしたセルを特定し（先行セルの出力は保持、タイムアウト時は `executed_path` は `null`）、無限ループや過大な計算量を修正する。必要なら `--cell-timeout` / `--timeout` を調整する。 |
| `crash` | `12` | ブラウザまたはサーバの異常終了 | `error_message` を確認して切り分ける。`PlaywrightTimeoutError` を含む場合はブラウザ／ブリッジ起動時のブートストール（自動 1 回リロード再試行後もタイムアウト）であり、恒常的障害ではないため**再試行可**。それ以外（OOM 等）は**盲目的にリトライせず**、`<runs_root>/<run_id>/server.log`・`worker.log` を確認してコードを軽量化する。 |
| `infra_error` | `13` | 入力パス不在・バイナリ未検出等 | **盲目的にリトライしない**。`error_message` を読み、入力ファイルパスや `JBOX_SERVER_BIN` / `EJS_JUPYTERLITE_DIR` の設定を修正する。 |
| `cancelled` | `14` | `cancel` / `SIGTERM` / `Ctrl-C` によるキャンセル完了 | 意図したキャンセルであればそのまま終了する。未完了のタスクが必要であれば、競合やキュー状況を確認した上で再投入する。 |

### エラー・切り詰め出力の読み方
- **トレースバック**: 通常の解析には ANSI エスケープが除去された `error.traceback_clean` を使います。生のエスケープ付き行配列が必要な場合のみ `error.traceback_raw` を参照します。
- **切り詰め時の全文取得**: `cells[i].stdout.truncated`（または `stderr.truncated`）が `true` で `truncation_layer == "api"` の場合、インライン `text` は先頭 8 KiB + 末尾 8 KiB に要約されています。全文が必要なら `full_artifact_ref`（例: `artifacts/logs/cell_00_stdout.txt`、`--out ./out` 指定時は `./out/logs/...`）をファイルとして読み取ってください。なお、同一セル出力が第 1 層（stdout 512 KiB / stderr 256 KiB）も同時に超過していた場合は `truncation_layer` が `"api"` で上書きされ、`full_artifact_ref` にはカーネル側で既に切り詰められた後のログが保存されます。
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
   - `session run-all <session_id>` を実行し、どの `index` のセルでエラーが出るか特定します（`stop_on_error=True` 固定のため最初のエラーで中断します）。
3. **該当セルの訂正と部分再実行**:
   - `session set-cell <session_id> --index <N> --source-file fixed_cell.py` で問題のセルだけを差し替えます。
   - `session run-cell <session_id> --index <N>` を実行し、続けて `<N+1>`, `<N+2>` ... と後続セルを順に再実行します（前半セルで読み込んだ変数や DataFrame はカーネル上に保持されたままになります）。
   - **終了コードの注意**: `session run-all` / `session run-cell` / `session exec` は、Python セル内でエラーが発生していても UDS RPC 自体が成功すれば終了コード **`0`** を返します。必ず出力 JSON の `status`（`"ok"` か `"error"` か）を確認してください。
4. **アドホック検査 (`session exec`)**:
   - 変数の型・件数・状態だけを確認したい場合は、ノートブックのセル配列を汚さずに `session exec <session_id> --code "print(df.shape, df.dtypes)"` を実行します。
5. **確定 (`session close`)**:
   ```bash
   uv run --project tools/agent-runner jbox-agent session close <session_id>
   ```
   これにより `artifacts/executed/` へ修正済み `.ipynb` と `session_result.json` が確定します。
   - **publish は人間の明示指示がある場合のみ**: `--publish-to /path/to/output_dir` は利用者の実ファイル領域へ書き出すオプションであり、エージェントが自律判断で指定してはいけません（通常は `artifacts/executed/` のパスを提示します）。また `session close --publish-to` はバッチ `run` と異なり `status == "succeeded"` ゲートなしで実行される点に注意してください（衝突時は `<stem>.<session_id><ext>`、再衝突時は `<stem>.<session_id>.<counter><ext>` としてフラットに非破壊コピーされます）。

---

## 4. やってはいけないこと（アンチパターン）

1. **原本ノートブックや利用者データディレクトリへの直接書き込み**
   - 必ず `run` または `session start` に渡して隔離コピー上で実行・訂正し、成果物は `artifacts/executed/`（または人間の明示指示がある場合のみ `--publish-to` / `publish_to`）経由で扱います。
2. **外部ネットワーク通信を前提としたコードの生成**
   - `pyfetch` や `urllib`、オンライン `pip install` 等の外部通信は STRICT ポリシーによりすべて失敗・遮断され、ブラウザ層に到達した試行（`pyfetch` 等）は `policy_audit.blocked_requests` に記録されます。必要な外部データはエージェント側で事前取得し `--input-file` で渡してください。
3. **巨大な出力を `print()` で流すこと**
   - カーネル側（512 KiB / 256 KiB）および API 側（16 KiB / 64 KiB）で切り詰められます。大量の集計結果や一覧データは CSV / Excel / JSON ファイルとして書き出し、`artifacts/files/` 経由で受け取ってください。
4. **セッションを開いたまま放置すること**
   - ブラウザ＋Pyodide は 1 セッションあたり数百 MB のメモリを消費します。作業完了時は必ず `session close` を呼び出してください（`--idle-ttl` / `--absolute-ttl` と `session gc` は異常時の安全網であり、通常の終了手段ではありません）。なお `session status` の実行は `idle_ttl` をリセットするため、監視目的で定期ポーリングすると自動タイムアウトが働かなくなる点に注意してください。
5. **`crash` や `infra_error` に対する盲目的なリトライ**
   - ブラウザ／ブリッジ起動時のブートストール（`status == "crash"` かつ `error_message` に `PlaywrightTimeoutError` を含む場合）は自動 1 回リロード再試行後のタイムアウトであり再試行可能ですが、それ以外の `crash` や `infra_error` は同じ条件で再実行しても同じ基盤エラーや OOM を繰り返します。必ず `error_message` と `server.log`（デタッチワーカーは `worker.log`、セッションは `daemon.log`）を確認して原因を取り除いてから再実行してください。

---

## 5. 実践上の注意

- **セルは小さく保つ**: バッチ実行ではセル単位タイムアウト（既定 60 秒）が適用されます。`session` でも `session start --cell-timeout`（既定 60 秒）でセル実行の上限を設定でき、超過したセルは `status: "timeout"` として返りますが、セッションは `kernel_hung` 状態へ遷移するため `session close` して新しいセッションを開始してください。重い処理や長いパイプラインは適切な粒度で複数セルに分割してください。
- **日本語グラフは追加設定なしで描ける**: プリロード時に `japanize-noto-sans-jp` と `matplotlib.rcParams["axes.unicode_minus"] = False` が自動設定されます。フォント設定用のボイラープレートを自前で書く必要はありません。
- **利用可能パッケージは `capabilities` とドキュメントで確認する**: Pyodide（WASM）環境では C 拡張を含む未移植パッケージは動作しません。`jbox-agent capabilities` ではプリロード済みパッケージを確認でき、その他の同梱オフライン wheel（`piplite.install(...)` で導入可能）や Pyodide 標準同梱パッケージは [bundled-packages.md](../references/bundled-packages.md) で確認できます。
- **実行モデルの違いを意識する**: `jbox-agent run` は毎回クリーンな使い捨てカーネル（ステートレス）で実行されます。前回のセル実行状態を引き継いで反復修正したい場合のみ `jbox-agent session` を使ってください。
- **MEMFS 同期の制限（サブディレクトリ・20 MB 超・隠しファイル・`.ipynb`）に注意**: MEMFS 自動同期は作業ディレクトリ直下の 20 MB 以下の通常ファイル（ドットで始まる隠しファイルと `.ipynb` を除く）のみを対象とします。サブディレクトリや対象外条件で出力すると同期されないため、生成ファイルはカレントディレクトリ直下へ通常のファイル名で出力してください。

---

## 6. MCP からの非同期ジョブワークフロー

MCP クライアントへの登録方法は [mcp-guide.md](./mcp-guide.md) を参照してください。

MCP (stdio) 経由でノートブックを実行する場合は、以下の非同期ジョブフローを基本とします（既定では `workers=1` の FIFO キューで直列実行されます）。

1. **環境確認**: `sandbox_list_capabilities()` を呼び出し、プリロード済みパッケージ（その他の同梱パッケージは [bundled-packages.md](../references/bundled-packages.md)）と `queue.effective_workers`・`running_count` / `queued_count` を確認します。
2. **ジョブ投入**: `sandbox_run_notebook(notebook_path="/path/to/notebook.ipynb", ...)` を呼び出し、即座に `job_id` を受け取ります（`wait_sec=0` が既定）。
3. **完了待機（ロングポーリング）**: `sandbox_get_job_status(job_id=..., wait_sec=15)` を呼び出して完了を待ちます。`status == "queued"` で順番待ちしている場合も、重複投入せず同じ `job_id` で待機してください。不要になった場合は `sandbox_cancel_job(job_id=...)` で取り消せます。
4. **結果取得**: `is_terminal == true` になったら `sandbox_get_job_result(job_id=...)` で完全な `RunResult` JSON を取得します。
5. **成果物読取 (`sandbox_read_artifact`)**:
   - **グラフ画像（PNG/JPEG/WebP/GIF）**: `sandbox_read_artifact(job_id, "artifacts/outputs/cell_01_out_00.png")` を呼ぶと `ImageContent` として直接画像を視覚確認できます。
   - **巨大ログ・CSV**: 128 KiB を超えるテキストは `truncated: true` と `next_offset_bytes` が返ります。`offset_bytes=next_offset_bytes` を指定して段階的に読み取ってください。

### CLI からの非同期ジョブワークフロー (`run --detach` + `jobs *`)
CLI で非同期実行する場合は以下の流れを使います:
1. `jbox-agent run draft.ipynb --detach` でジョブを投入し、`job_id` を受け取ります。
2. `jbox-agent jobs status <job_id>` または `jbox-agent jobs list` で状態を確認し、不要になったジョブは `jbox-agent jobs cancel <job_id>` で取り消せます。
3. `jbox-agent jobs result <job_id> --wait` で完了を待って `RunResult` エンベロープを取得します。**注意**: `jobs result` はジョブが完了（`ready: true`）していれば、ジョブの `status` が `cell_error` や `crash` であっても終了コード **`0`** を返すため、必ず JSON 内の `status` を判定してください（また `--wait` 中の `Ctrl-C` で自動キャンセルは行われません）。
4. 古い実行履歴の回収には `jbox-agent jobs gc`（`job.json` を持つジョブのみ対象）または `jbox-agent session gc`（死亡セッション・死亡ジョブ・その他の古い実行ディレクトリも回収）を使います。

### キュー・並列実行時の追加アンチパターン
- **キュー待ち中に同じノートブックを重複投入しない**: `queued` 応答は正常な待機状態です。再投入すると二重実行でキューを圧迫します。
- **CLI セッションとバッチ実行の併用時のメモリ注意**: `jbox-agent session *` は `workers` 制限の対象外です。バッチ実行とセッションを同時に動かすとそれぞれのブラウザ＋Pyodide がメモリを消費するため、不要になったセッションは必ず `jbox-agent session close` で終了してください。

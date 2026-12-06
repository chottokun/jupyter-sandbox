# MCP クライアント利用ガイド (`jbox-agent mcp`)

本書は、JupyterSandbox のエージェント連携レーンを **MCP (stdio) 経由**で利用するための、クライアント側の実用ガイドです。サーバ側の仕様（コマンド引数・`RunResult` スキーマ・上限値）は [api.md](./api.md)、エージェントとしての振る舞い（生成→実行→検証のループ、訂正手順、アンチパターン）は [agent-guide.md](./agent-guide.md) を参照してください。本書は「MCP クライアントへの登録」「ジョブ契約の使い方」「運用上の注意」に絞ります。

## 実証状況について（最初にお読みください）

- 本書に記載する**サーバ側の仕様**（ツール一覧、引数、ジョブ契約、上限値）は、実装コードで裏取りした、クライアントに依存しない事実です。
- **クライアント別の登録・動作**については実証状況が異なります:
  - **agy**: **実証済み**です（2026-12-06）。登録コマンドの形式を agy 本体のヘルプで確認した上で、agy 自身をクライアントとして capabilities の確認、グラフ作成ノートブックの実行（画像 artifact の生成を含む）、エラーノートブックのエラーを読んで修正版を作成・再実行する訂正ループまでを通しました。
  - **Claude Code / Codex**: **未実証**です。設定例は各ツールの一般的な stdio 登録形式を示す参考であり、本サーバとの組み合わせでの動作を保証するものではありません。

---

## 1. 前提

- 本 MCP サーバは **stdio 専用**です。ネットワークポートは開きません。MCP クライアントが子プロセスとして起動し、クライアントの終了とともに終わる**非常駐**のサーバです。
- そのため、利用は**同一端末・同一ユーザー**の信頼境界の中に限ります（→ [5. セキュリティ注意](#5-セキュリティ注意)）。
- 前提条件は [api.md](./api.md) の「2. 起動方法と前提」と同じです: `uv` が利用可能であること、Rust サーババイナリと JupyterLite ビルド済みディレクトリが存在すること。
  - **版数結合**: `JBOX_SERVER_BIN` / `EJS_JUPYTERLITE_DIR` で個別パスを指定する場合も、Rust バイナリ・`jupyterlite/` バンドル・`agent-runner` は必ず同一リリースのセットで揃えてください（混在させるとブリッジが起動せず実行が失敗します）。
- 起動コマンド:

  ```bash
  uv run --project <repo>/tools/agent-runner jbox-agent mcp [--workers N]
  ```

  - `<repo>` はリポジトリのクローン先です。`--project` には**絶対パス**を指定してください。Runner はまず現在の作業ディレクトリ（`cwd`）から上位へリポジトリルートを探索し、見つからない場合にパッケージの配置場所から解決します（解決順は api.md §2）。関係のないディレクトリから起動した場合は意図どおりパッケージ側のリポジトリが使われますが、別のクローンや git worktree 配下から起動すると `cwd` 側が優先される点に注意してください。
  - 環境変数 `JBOX_SERVER_BIN` / `EJS_JUPYTERLITE_DIR` / `JBOX_RUNS_ROOT` / `JBOX_WORKERS` は、クライアント側の env 設定で渡せます（api.md §8）。

---

## 2. クライアントへの登録

登録名は任意です。本書では `jupyter-sandbox` で統一します（サーバ自身が名乗る名前も `jupyter-sandbox` です）。以下、パスは自分のクローン先に読み替えてください。

### 2.1 agy（実証済み）

```bash
agy mcp add jupyter-sandbox uv run --project /path/to/jupyter-sandbox/tools/agent-runner jbox-agent mcp
```

- 形式は `agy mcp add [flags] <name> <commandOrUrl> [args...]` で、`--type` の既定は `stdio` です。フラグは `<name>` より前に置く必要があります（agy のヘルプで確認済み）。
- 環境変数は `--env KEY=value`（繰り返し可）で渡せます。同時実行上限を変える場合は、サーバ側の引数として末尾に付けます: `... jbox-agent mcp --workers 2`（→ [4. workers の指針](#4-workers-の指針)）。
- 登録の確認・削除は `agy mcp list` / `agy mcp remove jupyter-sandbox` です。設定はユーザーレベルの `~/.gemini/config/mcp_config.json` に保存されます。

### 2.2 Claude Code（未実証・一般形式の参考）

> [!WARNING]
> 本節は**未実証**です。以下は Claude Code の一般的な stdio 登録形式を示す参考であり、本サーバとの組み合わせでの動作は確認していません。

```bash
claude mcp add jupyter-sandbox -- uv run --project /path/to/jupyter-sandbox/tools/agent-runner jbox-agent mcp
```

または、プロジェクト共有の `.mcp.json`（もしくはユーザ設定）に次の形式で記述します:

```json
{
  "mcpServers": {
    "jupyter-sandbox": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--project", "/path/to/jupyter-sandbox/tools/agent-runner", "jbox-agent", "mcp"]
    }
  }
}
```

### 2.3 Codex（未実証・一般形式の参考）

> [!WARNING]
> 本節は**未実証**です。以下は Codex の一般的な stdio 登録形式を示す参考であり、本サーバとの組み合わせでの動作は確認していません。

```bash
codex mcp add jupyter-sandbox -- uv run --project /path/to/jupyter-sandbox/tools/agent-runner jbox-agent mcp
```

または `~/.codex/config.toml` に次の形式で記述します:

```toml
[mcp_servers.jupyter-sandbox]
command = "uv"
args = ["run", "--project", "/path/to/jupyter-sandbox/tools/agent-runner", "jbox-agent", "mcp"]
```

> [!NOTE]
> **クライアント共通の起動タイムアウト注意**: クライアントには MCP サーバ起動のタイムアウトがあります（例・未実証: Codex の `startup_timeout_sec` 既定 10 秒とされる設定など）。初回起動時は `uv` の依存解決に時間がかかり、これを超える場合があります。接続がタイムアウトする場合は、先に CLI で `uv run --project <repo>/tools/agent-runner jbox-agent capabilities` を一度実行して依存を解決しておくか、クライアント側の起動タイムアウトの延長を検討してください。

---

## 3. ツール一覧とジョブ契約

公開ツールは次の 7 つです（静的公開。引数の詳細は api.md §3.5）。

| ツール | 役割 |
|---|---|
| `sandbox_list_capabilities` | 環境（プリロード済みパッケージ）・上限値・キュー状態の確認 |
| `sandbox_run_notebook` | ノートブック実行ジョブの投入 |
| `sandbox_get_job_status` | ジョブの状態・キュー位置・完了可否の照会（ロングポーリング可） |
| `sandbox_get_job_result` | 完了ジョブの `RunResult` 取得 |
| `sandbox_cancel_job` | `queued` / `running` ジョブのキャンセル |
| `sandbox_list_jobs` | ジョブ一覧とキュー統計 |
| `sandbox_read_artifact` | 成果物（画像・テキスト・生成ファイル）の読み取り |

セル粒度セッション（CLI の `jbox-agent session *`）は MCP では公開していません（バッチ先行方針。api.md §6）。

### ジョブの流れ

1. **環境確認（初回）**: `sandbox_list_capabilities` でプリロード済みパッケージと `queue`（`effective_workers`、`running_count` / `queued_count`）を確認します（その他の同梱オフラインパッケージは [bundled-packages.md](../references/bundled-packages.md) を参照）。
2. **投入**: `sandbox_run_notebook(notebook_path, ...)` を呼ぶと、即時に `{job_id, run_id, status, queue_position, workers_limit, artifacts_dir, result, message}` が返ります。`status` は `queued` / `running`、または（早期に失敗・完了した場合）終端状態のいずれかです。`wait_sec`（`0` 未満はエラー、最大 `60` 秒へクランプ）を指定すると、その時間だけ完了を待ってから応答し、完了していれば `result` に `RunResult` が含まれます。
3. **待機**: `sandbox_get_job_status(job_id, wait_sec=...)` で状態を追います。`wait_sec` は最大 `30` 秒（`0` 未満はエラー、`30` 超はクランプ）のロングポーリングです。`is_terminal == true` になるまで繰り返してください。`queued` は正常な待機状態なので、**同じノートブックを重複投入しない**でください。
4. **結果取得**: `sandbox_get_job_result(job_id)` が `{job_id, status, ready, queue_position, result}` を返します。未完了時は `ready: false`、`result: null` です。`result` の読み方（`status` ごとの判断、トレースバック、切り詰め）は agent-guide.md §2 と api.md §5 を参照してください。
5. **成果物の読み取り**: `sandbox_read_artifact(job_id, artifact_path, offset_bytes=0, max_bytes=None, encoding="auto")` で、パスは `RunResult` の `artifacts[].artifact_path` や `cells[].rich_outputs[].artifact_refs`（MIME タイプをキーとするオブジェクト、例: `{"image/png": "artifacts/outputs/..."}`）を使います。先頭の `"artifacts/"` は自動除去されるため、`artifacts/outputs/...` と `outputs/...` のどちらも指定できます（`max_bytes < 1` はエラー、上限超の `max_bytes` は各上限値にクランプ）。
   - 画像（PNG/JPEG/WebP/GIF）: 4 MiB まではメタデータ + `ImageContent` で返り、視覚確認できます（4 MiB 超は `encoding: "metadata_only"`）。
   - テキスト（`encoding="text"` 明示含む）: 128 KiB 単位で返ります。`truncated: true` の場合は `offset_bytes` に `next_offset_bytes` を指定して続きを読んでください。
   - その他のバイナリ: 既定（`encoding="auto"`）では `encoding: "metadata_only"`、`encoding="base64"` 明示時は 512 KiB まで Base64 で返ります（512 KiB 超は `encoding: "metadata_only"`）。
6. **キャンセル**: 不要になったジョブは `sandbox_cancel_job(job_id)` で取り消せます。終端済みジョブへのキャンセルは `accepted: false` で冪等です。

---

## 4. workers の指針

- 同時実行上限 `workers` の既定は **1** です（解決順: `jbox-agent mcp --workers` 引数 > 環境変数 `JBOX_WORKERS` > 既定 1）。枠が埋まっている間の投入は FIFO キューで待機します。同時に保持できるアクティブジョブの上限は **64 件**で、超過した投入はエラー（`Queue limit reached`）になります。
- **workers=2 の実測**（Phase 2 検証）: 2 本の同時実行でも所要時間は単独実行と同等で、メモリ増分は約 1.9 GB、同名ファイル出力の混線なし、残存プロセスなしでした。メモリに余裕のある端末では opt-in として使えます。
- ただし並列化はスループット目的ではありません。同時に走る分だけヘッドレスブラウザ + Pyodide のメモリと CPU を消費し、マシン負荷が高いとブートが極端に遅くなることがあります（→ [6. トラブルシューティング](#6-トラブルシューティング)）。迷ったら 1 のままにしてください。
- CLI のセル粒度セッションは `workers` 制御の対象外です。セッションを開いたままバッチ実行を並列に走らせると、その分メモリが積み上がります。不要なセッションは `jbox-agent session close` で終了してください。

---

## 5. セキュリティ注意

- **叩ける者 = 実行権限**: 本サーバのツールはノートブック実行、すなわちコード実行そのものです。MCP を登録するクライアント／エージェントは、コード実行を許可する相手だけに限ってください。前提は stdio・同一端末・同一ユーザーであり、他ユーザーやリモートマシンからの利用は想定していません。
- **publish／`out_dir` の扱い（人間の明示指示でのみ）**: `sandbox_run_notebook` の `publish_to`（CLI の `--publish-to`）は利用者の実ファイル領域へ書き出す経路であり、エージェントが人間の明示指示なしに自動で使う運用にはしないでください。バッチ実行（`sandbox_run_notebook` / `jbox-agent run`）の `publish` は `status == "succeeded"` のときのみ非破壊コピーで行われますが、CLI の `session close --publish-to` は成功ゲートなしで無条件に実行される点に注意してください。また、`sandbox_run_notebook` の `out_dir`（CLI の `--out`）も `<runs_root>` 外の任意のホストディレクトリへ書き出す経路であり、既存ファイルを上書きし、失敗時にも出力します。
- **キュー投入の節度**: アクティブジョブの上限は 64 件です。完了を待たずに大量に投入しないでください。ジョブストアと成果物は `<runs_root>`（既定 `~/.cache/jupyter-sandbox-agent/runs`）に残るため、ディスクも消費します。古い実行ディレクトリは `jbox-agent jobs gc`（既定で 24 時間超を削除）で回収できます。
- 実行そのものの隔離（原本不干渉・通信遮断 STRICT・使い捨て環境）については api.md §1 のとおりです。

---

## 6. トラブルシューティング

| 症状 | 確認・対処 |
|---|---|
| ツールがクライアントに現れない／サーバが起動しない | 登録した command / args の誤りが典型です。登録と同じコマンドをターミナルで直接実行し、起動直後に終了する場合は stderr のエラーを確認してください。`uv` が PATH 上にあることも確認してください。 |
| `infra_error` が返る | 入力ファイル不在、サーババイナリ／JupyterLite ディレクトリ未検出が主因です。CLI の `jbox-agent capabilities` で解決状態を確認し、必要なら `JBOX_SERVER_BIN` / `EJS_JUPYTERLITE_DIR` をクライアントの env 設定で渡してください。原因を取り除く前に盲目的にリトライしないでください（agent-guide.md §4）。 |
| ジョブが `timeout` になる | 全体タイムアウト（`timeout_sec`、既定 300 秒）またはセルタイムアウト（`cell_timeout_sec`、既定 60 秒）です。重い処理はセルを分割するか、両パラメータを延ばしてください。無限ループの可能性も疑ってください。 |
| 稀にブラウザ／ブリッジ起動で失敗する（ブートストール） | JupyterLite / WebKit のブートには、偶発的に約 117 秒のストールが発生することが実測で知られています。ブラウザ／ブリッジ起動（`openNotebook` / プリロードより前の段階）でのブリッジ待機（`min(60, timeout_sec)` 秒）がタイムアウトすると、ランナーは自動で 1 回ページをリロードして再試行します。2 回目の待機もタイムアウト（または全体 `timeout_sec` を超過）した場合のみ失敗し、二重タイムアウト時は `status == "crash"`（終了コード `12`、`error_message` に `PlaywrightTimeoutError` を含む）となります。OOM 等による `crash` と区別し、`error_message` に `PlaywrightTimeoutError` を含むブートストール起因の `crash` であれば恒常的障害ではないため**再試行が対処**です。 |
| `Queue limit reached (max_queue_size=64)` エラーが出る | アクティブジョブ（`queued` + `running`）が上限 64 件に達しています。`sandbox_list_jobs`（CLI は `jbox-agent jobs list`）で状態を確認し、完了待ち・不要ジョブの `sandbox_cancel_job` での取り消し、または死亡ワーカーが残っている場合は `jbox-agent jobs gc` を実行してください。 |
| `sandbox_read_artifact` が失敗する／`metadata_only` が返る | `PermissionError` はパストラバーサル・`artifacts_dir` 外へのシンボリックリンク脱出・絶対パス・バックスラッシュ指定が原因です。`FileNotFoundError` は存在しない `job_id` やファイルパスです。また、画像 4 MiB 超・バイナリ 512 KiB 超（またはバイナリの `encoding="auto"`）ではエラーではなく `encoding: "metadata_only"` が返ります。 |
| ジョブが `queued` のまま進まない | `sandbox_list_jobs`（CLI では `jbox-agent jobs list`）で `running` のジョブを確認してください。死亡したワーカーは自動的に検知・回収される設計ですが、状態が残る場合は `jbox-agent jobs gc` を実行してください。不要なジョブは `sandbox_cancel_job` で取り消せます。 |
| セッションが残っている | CLI の `jbox-agent session list` で確認し、`session close` で終了してください。応答しないセッションは `session gc` で回収できます。 |

---

*サーバ側の詳細仕様は [api.md](./api.md)、エージェントの振る舞いとアンチパターンは [agent-guide.md](./agent-guide.md) を参照してください。*

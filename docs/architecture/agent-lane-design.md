---
type: Architecture Design
title: エージェント連携レーン設計書
description: JupyterSandbox（Tauri 2 + Pyodide JupyterLite）に対し、外部エージェントがノートブックをヘッドレス実行・検証し、実行確認済みノートブックを利用者へ引き渡すための設計書。
tags:
  - architecture
  - agent
  - headless
  - pyodide
  - security
  - strict-policy
  - mcp
status: approved
approved_at: '2026-12-05'
generated:
  by: agent:design-neon
  at: '2026-12-05T12:10:00Z'
amended:
  by: agent:design-neon
  at: '2026-12-05T12:35:00Z'
---

# エージェント連携レーン設計書

本書は、`JupyterSandbox`（リポジトリ: `jupyter-sandbox`、Tauri 2 本番版）に対して、外部エージェント（Hermes Agent 系等）がノートブックを生成・ヘッドレス実行・検証し、あるいは**利用者が作成した既存ノートブックを隔離環境で訂正・実行確認**して、「実行確認済み」のノートブックを利用者へ安全に引き渡すための **エージェント連携レーン** のアーキテクチャ設計を定義する。

> [!IMPORTANT]
> 本書では **コード・実測に基づく事実**（根拠となるファイル／モジュール名を付記）と、**設計決定・推測・要確認事項** を明示的に区別して記述する。
> また、初版で提示した判断分岐 8 件は 2026-12-05 に利用者承認を得たうえで、CLI セッション型操作の Phase 1 先行導入・利用者ノートブック訂正用途・公式ドキュメント成果物化・実装方式（セッションデーモンおよび実行ブリッジ拡張）の決定を反映し、第 7 章の **決定事項** として確定している。

---

## 0. 背景・現状の事実整理と不足部品

コードベースおよび検証記録から確認できる現行システムの事実は以下の通りである。

| 項目 | 確認された事実 | 根拠（ファイル / モジュール） |
|---|---|---|
| **サーバ単体起動** | `EJS_SERVER_ONLY=1` で Tauri GUI を起動せず組み込み Rust HTTP サーバ（`tiny_http`, 8 スレッド）のみ起動し、標準出力に `EJS_SERVER_URL=http://127.0.0.1:<port>` を出力する。ポートは `58888..=58988` を順次探索し、全占有時は `:0` にフォールバックする。 | `src-tauri/src/main.rs` (`main`), `src-tauri/src/server.rs` (`bind_server`, `start`) |
| **ルーティングとカーネル不在** | Rust サーバが処理するのは `/api/contents/*` と `jupyterlite/` 静的配信（および `jupyter-lite.json` への設定動的注入）のみ。サーバ側に `/api/kernels` や WebSocket カーネルエンドポイントは存在しない。Python はブラウザ／WebView 内の Pyodide (`314.0.5`) WASM Worker でのみ実行される。 | `src-tauri/src/server.rs` (`handle_connection`, `handle_static`, `build_jupyter_lite_json_body`), `docs/architecture/version-matrix.md` |
| **Contents API** | `GET / PUT / POST(newUntitled, copy_from) / PATCH / DELETE` および `checkpoints` が実装済み（移行後回帰 22/22 PASS）。`resolve_safe_path` により NULL バイト・`..`・シンボリックリンク経由の `<notebooks_dir>` 外脱出を `403` で拒否する。一方で認証トークン検証はなく、`Access-Control-Allow-Origin: *` を返す。 | `src-tauri/src/contents.rs` (`resolve_safe_path`, `add_cors_headers`, `dispatch`), `docs/archive/tauri-migration/RESULTS.md` |
| **データ保存先解決** | 優先順位は `EJS_DATA_DIR` > bootstrap `settings.json` > ポータブル（`exe_dir/portable.marker` または `exe_dir/data`）> レガシーリダイレクト > Documents 配下の `JupyterSandbox`。起動時に `seed_initial_notebooks` が 5 つのサンプル `.ipynb` を未存在時のみ作成する。 | `src-tauri/src/config.rs` (`RuntimePaths::resolve`, `resolve_data_dir_from_inputs`, `seed_initial_notebooks`) |
| **STRICT 隔離** | Rust サーバは全静的応答に厳格 CSP（`connect-src 'self' blob: data: http://127.0.0.1:{port} ws://127.0.0.1:*`）および COOP/COEP/CORP を付与する。Tauri シェルは `on_navigation`（ローカルオリジンと `about:blank` のみ許可）と `on_new_window`（全面 `Deny`）を強制する。Playwright WebKit で外部 `fetch`・LAN `fetch`・カーネル内 `pyfetch` の遮断が実証済み。 | `src-tauri/src/server.rs` (`add_static_headers`), `src-tauri/src/main.rs`, `tests/e2e/check_network_block.py`, `docs/architecture/security-network-policy.md` |
| **自前拡張の挙動** | `preload-extension` は `INotebookTracker` に依存し、`NotebookPanel` のカーネル起動時に `pyodide.loadPackage` / `piplite.install` / `japanize_noto_sans_jp` 自動登録 / MEMFS↔Host 双方向同期（カレントディレクトリ直下のみ、20 MB 上限、`.ipynb` 除外）を実行する。`host-drive-extension` はデフォルトドライブを `/api/contents` に置換し、`shim.js` + `bridge.rs` の許可リスト（`pending_export_targets`）経由でダイアログ I/O を行う。`ai-copy-extension` は UI ボタン経由の人間向けプロンプトコピーを担う。 | `packages/preload-extension/src/index.ts`, `packages/host-drive-extension/src/index.ts`, `packages/ai-copy-extension/src/index.ts`, `src-tauri/src/bridge.rs`, `src-tauri/src/shim.js` |
| **ヘッドレス実証と制約** | Gate A（`tests/e2e/e2e_webkit.py`）で Playwright WebKit + Rust サーバによるプリロード実行・MEMFS→Host 同期が実証済み。Gate B / Check 1 で WebKitGTK 2.52.6 上は `COEP: require-corp` でも `SharedArrayBuffer` が `undefined`（シングルスレッド動作）と確認済み。 | `tests/e2e/e2e_webkit.py`, `docs/archive/tauri-migration/RESULTS.md` (Gate A, Gate B, Check 1) |
| **stdout 洪水知見** | 単一セルで 3,000 行（~290 KB）または 30,000 行（~2.9 MB）を `print` すると 240 s / 600 s 経っても完了しない（クラッシュやページフリーズはしないが実行パイプラインが停滞）。原因は JupyterLab フロントエンド＋Pyodide ストリーム経路。`overrides.json` の `maxNumberOutputs: 20` 等は複数出力アイテム数のみ抑え、単一ストリーム肥大化は防げない。本命対策の「カーネル側 stdout 上限」は未実施（フォロー項目 Phase B）。 | `overrides.json`, `docs/archive/tauri-migration/RESULTS.md` (Large-output stress test) |

### 埋めるべき 3 つの不足部品

1. **UI 非依存の実行 API**: DOM クリックやキーボード操作に頼らず、ノートブックの投入・全セル実行・終了検知を行う契約。
2. **機械可読な結果返却**: `stdout`/`stderr`、リッチ出力（画像・HTML・表）、構造化エラー（トレースバック）、生成ファイル差分、および切り詰め・セキュリティ監査情報を一貫した JSON で返す仕組み。
3. **セッション分離**: 同時実行・利用者データ・ホスト OS から隔離され、かつ STRICT ポリシーを損なわない実行単位。

---

## 1. 実行 API の形

### 1.1 設計上の分離: 「外部 API の契約」と「内部の実行駆動」

候補を比較するにあたり、**外部エージェントに公開する API 契約**と、**内部で Pyodide を動かす実装配置**を分けて評価する必要がある。なぜなら Pyodide がブラウザ／WebView 内でしか動かない以上、どの API 形態を選んでも内部の実行実体はブラウザ文脈に置かれるためである。

### 1.2 候補比較

| 候補 | 概要 | 実装コスト | 分離の強さ | 既存資産の再利用 | STRICT ポリシーとの整合 | 判定 |
|---|---|---|---|---|---|---|
| **(a-1) Rust サーバ統合型実行 API** | `src-tauri/src/server.rs` に `/api/contents` と並べて実行エンドポイント（例: `POST /api/agent/runs`）を追加し、Rust サーバ自身がヘッドレスブラウザを管理・駆動する。 | **高**（`tiny_http` 同期 8 スレッド構造の上で非同期ジョブ管理・ブラウザプロセス監視・マルチ `data_dir` 対応を実装する必要あり） | **中**（単一サーバ内の複数 `notebooks_dir` 分離を自前実装する必要があり、デスクトップ版とコードベースが密結合） | **中**（Rust サーバを直接使うが、Tauri 配布バイナリにエージェント管理責務が混入する） | **中〜高**（サーバ CSP はそのまま効くが、デスクトップ版バイナリに余計な実行制御パスが増える） | 不採用（将来オプション） |
| **(a-2) ジョブ型実行 API + 外部ランナー分離型（推奨）** | Contents API (`/api/contents`) はファイル I/O 専用として無改造に保ち、上位の **Agent Runner（CLI / 薄い MCP / 必要時 HTTP）** が高水準の実行契約（Run 単位の入出力）を提供。内部で **1 Run = 1 隔離 `EJS_SERVER_ONLY=1` サーバ + 1 ヘッドレスブラウザ（UI 非依存ブリッジ駆動）** を束ねる。 | **低〜中**（既存 `EJS_SERVER_ONLY=1` と `EJS_DATA_DIR` をそのまま活かし、オーケストレータを独立実装できる） | **最高**（Run ごとに OS プロセス・ポート・一時 `data_dir`・ブラウザコンテキストを完全分離） | **最高**（`server.rs`, `contents.rs`, `config.rs`, `jupyterlite/`, `preload-extension` をほぼ無改造で再利用） | **最高**（STRICT 版デスクトップバイナリを一切汚さず、サーバ CSP＋ブラウザ側許可リスト遮断の二層防御を実現） | **推奨** |
| **(b) Jupyter カーネルプロトコル（WebSocket）直接接続** | 標準 Jupyter Server の `/api/sessions` + `/api/kernels/<id>/channels` (WebSocket) を実装し、エージェントが Jupyter プロトコルで直接セルを実行する。 | **極めて高**（現行 `server.rs` に WS/カーネル層は皆無。`tiny_http` 置換または別 WS サーバ構築＋ブラウザ内 Pyodide との中継プロトコル実装が必要） | **中**（ステートフルな長時間セッション管理・クリーンアップ漏れリスク増） | **低**（既存 HTTP 構造・E2E 資産との親和性が低い） | **中**（`ws://127.0.0.1:*` 上で任意実行チャネルが開くため、認証・Origin 検証を厳格に新設する必要あり） | 不採用 |
| **(c) Gate A ハーネス転用（UI DOM 駆動）** | `tests/e2e/e2e_webkit.py` をそのまま拡張し、エージェント側が Playwright で JupyterLab UI のクリック・キーボード入力・DOM テキスト取得を行う。 | **最小**（既存スクリプトの流用のみ） | **低〜中**（隔離・後始末の責務が呼び出し側へ漏れやすい） | **高**（Gate A そのまま） | **高**（同一サーバ CSP を利用） | 不採用（PoC 試作未満） |

### 1.3 決定案: バッチ「Run API」と CLI セル粒度「Session 操作」の二層契約

採用方針は **(a-2) ジョブ指向の実行 API（外部ランナー分離型）** を軸とし、**MCP ツール面はバッチ Run 型先行** としつつ、**CLI には Phase 1 からセル粒度のセッション型操作を併設する** 二層構成である（第 5.3 章・第 7 章 決定 #8 参照）。

1. **Contents API に実行責務を混ぜない**: `src-tauri/src/contents.rs` は Jupyter `FileContentsManager` 互換（CRUD・`copy_from`・`checkpoints`）に専念させ、回帰 22/22 PASS の安定性を維持する。
2. **バッチ契約（1 ノートブック一括検証 = 1 Run）**:
   - エージェント生成ノートブックの自律検証・CI 検証では、**「入力 `.ipynb`（＋任意のデータファイル）のコピーを渡し、全セルを実行し、構造化結果 JSON・実行済み `.ipynb`・生成ファイルを受け取ること」** が基本単位となる。
   - MCP（Phase 2）ではこの Run 型を最初の公開ツール面として集中実装する。
3. **セッション契約（Phase 1 CLI 先行: 1 隔離ノートブック対話 = 1 Session）**:
   - 利用者が作成したノートブックの訂正・実行確認では、「エラーの出たセルを訂正し、**直したセルから先だけ再実行する**」操作が自然であり、毎回コールドスタートして先頭から再実行するコストを避けたい。
   - そのため CLI では Phase 1 から `session start` → セル参照／訂正／単体・範囲実行／コード文字列実行 → `session close` のセッション型操作を提供する。

```mermaid
flowchart LR
    Agent["外部エージェント (Hermes / CLI / MCP)"] -->|"RunRequest / Session コマンド"| Runner["Agent Runner オーケストレータ"]
    Runner -->|"EJS_SERVER_ONLY=1 + EJS_DATA_DIR=隔離Dir"| RustSrv["既存 Rust サーバ (server.rs / contents.rs)"]
    Runner -->|"Headless + URL許可リスト遮断"| Browser["ヘッドレスブラウザ (WebKit / Chromium)"]
    Browser <-->|"127.0.0.1 動的ポート (厳格CSP + Contents API)"| RustSrv
    Browser -->|"UI非依存実行結果 + 監査ログ"| Runner
    RustSrv -->|"実行済み .ipynb + 同期済み生成ファイル"| Runner
    Runner -->|"RunResult / Session結果 JSON + artifacts"| Agent
```

#### 論理 API 契約（CLI / MCP / 将来 HTTP で共通スキーマを共有）

将来ローカル HTTP 表面を追加する場合の参考エンドポイントと、CLI/MCP での対応操作は以下の通りである。

| 操作 | 論理エンドポイント（HTTP 採用時） | CLI 相当（Phase 1） | MCP ツール相当（Phase 2 先行 / 将来拡張） | 役割 |
|---|---|---|---|---|
| ノートブック一括実行 | `POST /api/v1/runs` | `jbox-agent run <nb.ipynb>` | `sandbox_run_notebook`（Phase 2 必須） | 隔離環境を作成し、入力ノートブックのコピーを全セル（または指定範囲）実行して `RunResult` を返す |
| セッション開始 | `POST /api/v1/sessions` | `jbox-agent session start <nb.ipynb>` | *Phase 2 後半〜3 任意拡張* | 隔離環境を起動し、入力ノートブックのコピーを開いてプリロード完了まで待機。`session_id` を返す |
| セッション内セル操作 | `POST /api/v1/sessions/{id}/...` | `jbox-agent session get-cells / set-cell / run-cell / exec` | *Phase 2 後半〜3 任意拡張* | カーネル状態を保持したままセル一覧取得、ソース差し替え（訂正）、`index`/`cell_id` 指定実行・範囲再実行、任意コード文字列実行を行う |
| セッション終了 | `DELETE /api/v1/sessions/{id}` | `jbox-agent session close <session_id>` | *Phase 2 後半〜3 任意拡張* | MEMFS 同期・`.ipynb` 保存・`artifacts/` 確定を行い、ブラウザ・Rust サーバ・一時領域を破棄する |
| パッケージ一覧確認 | `GET /api/v1/capabilities` | `jbox-agent capabilities` | `sandbox_list_capabilities`（Phase 2 必須） | 同梱 Pyodide/wheel パッケージ一覧、既定プリロード、上限値（タイムアウト・stdout 上限）を返す |
| 成果物取得 | `GET /api/v1/runs/{id}/artifacts/{path}` | 出力ディレクトリ参照（および明示 `--publish-to`） | `sandbox_read_artifact`（Phase 2 必須） | 生成された画像・CSV・ログ・実行済み `.ipynb` を取得する |

> [!NOTE]
> `run` および `session start` の入力は常に読み取り専用として扱い、**入力ファイル群（`.ipynb` + データファイル）を隔離作業領域へ明示コピーするステージング手順**を標準とする（第 4 章・第 5.1 章参照）。原本ノートブックには一切触れない。

---

## 2. 実行の実体

### 2.1 前提制約: ブラウザ／WebView 文脈でしか動かさない理由

Pyodide (`314.0.5`) はブラウザ／WebView の WASM 環境に依存する。ホスト OS のネイティブ Python（CPython）で代替実行してはならない理由は以下の 2 点である。

1. **隔離の崩壊**: ホスト Python で LLM 生成コードを実行すると、OS コマンド実行・ファイルシステムアクセス・外部通信が可能になり、JupyterSandbox の存在意義であるサンドボックス保証が失われる。
2. **実行互換性の乖離**: Pyodide では C 拡張を伴う未移植パッケージが使えず、`piplite`・同梱 wheel・`japanize-noto-sans-jp` 自動登録・MEMFS 20 MB 制約といった固有条件がある。Pyodide 上で実行して初めて「利用者の JupyterSandbox でそのまま動く」証明になる。

### 2.2 ヘッドレス実行の 2 方式と段階的採用

ヘッドレスブラウザ内で Pyodide を UI 非依存に駆動する方法には、以下の 2 方式がある。

#### 方式 2-B（Phase 1 決定）: JupyterLab サービス API 直接駆動（非 UI 実行ブリッジ）

JupyterLab ページ（`/lab/index.html`）をヘッドレスブラウザで開くが、Gate A (`tests/e2e/e2e_webkit.py`) のような DOM クリック・キーボード入力（`.jp-LauncherCard`, `.cm-content`, `Shift+Enter`）は**一切使わない**。代わりに、専用の独立 JupyterLab 拡張 `packages/agent-bridge-extension`（第 2.3 章参照）が JupyterLab の内部サービス（`IDocumentManager`, `INotebookTracker`, `NotebookPanel.sessionContext`, セルモデル, `kernel.requestExecute`）を直接操作する関数群をページ内（`window.__JBOX_AGENT_BRIDGE__`）へ公開し、Playwright の `page.evaluate()` から呼び出す。

* **動作シーケンス**:
  1. `docManager.open(notebookPath)` で隔離 `notebooks/` 内の対象 `.ipynb` を開く。
  2. `preload-extension` が公開するプリロード完了インターフェース（`window.__JBOX_PRELOAD__.waitForPreload(sessionId)`、第 2.3 章参照）を `await` し、DOM トースト `#sandbox-status-toast` に一切依存せずプリロード完了を確定待機する。
  3. セル実行を行う:
     * **バッチ Run**: 先頭から 1 セルずつ（または指定範囲を）`kernel.requestExecute` で実行し、`iopub` メッセージから `stream` / `display_data` / `execute_result` / `error` を直接収集しつつ、セルモデルの `outputs` と `execution_count` を更新する。
     * **CLI セッション操作**: 開いた `NotebookPanel` とカーネル状態を維持したまま、ブリッジ経由で `getCells()`・`setCellSource(target, source)`・`runCell(target)`（`index` / `cell_id` 指定または範囲実行）・`execCode(code)`（ノートブックセルを変更しないアドホック実行）を繰り返し受け付ける。
  4. 実行完了後（セッションでは `close` 時または明示同期時）、明示的に `await builtins._sandbox_push_memfs_files()` を完了待ちする（現行 `preload-extension/src/index.ts` L280-288 の `post_run_cell` は `loop.create_task` の非同期起動であり完了保証がないため、明示 `await` でレースを防ぐ）。
  5. `context.save()` で実行済み `.ipynb` を HostDrive (`/api/contents`) 経由でホストディスクへ永続化する。
* **長所**:
  * `jupyterlite-pyodide-kernel 0.8.5`・IPython マジック・トップレベル `await`・`preload-extension`・`host-drive-extension` が**デスクトップ版と 100% 同一**に動作する。
  * DOM セレクタ破損・フォーカス欠落（`RESULTS.md` Phase 2 で報告された Xvfb 下のフォーカス問題等）から完全に解放される。
  * 同一ブリッジでバッチ実行と Phase 1 CLI セッション型操作（セル参照・訂正・任意セル実行）の両方を自然に支えられる。
* **短所**:
  * JupyterLab 4 のフロントエンド資産ロード時間（数秒）とメモリオーバーヘッドがかかる。
  * セル出力を JupyterLab のモデルへ反映するため、Phase 0 の「カーネル側 stdout 上限」がないと大量 `print` 時の再描画停滞（`RESULTS.md`）の影響を受け得る。

#### 方式 2-A（Phase 3 本命候補）: 専用 UI レス・ランナー HTML（Raw Pyodide + IPython）

JupyterLab UI を一切ロードせず、同じ Rust サーバから配信される極小ページ（例: `/agent-runner/index.html`）で Web Worker 上の `./static/pyodide/pyodide.mjs` を直接ロードする（`RESULTS.md` Gate B の `pyodide-test.html` で raw Pyodide 起動自体は実証済み）。`/jupyter-lite.json` からプリロード設定を読み、`preload-extension` と共通化した初期化 Python を流したうえで、Worker 内で IPython `InteractiveShell` を駆動し、`nbformat v4.5` の JSON を直接生成して `/api/contents` へ PUT する。

* **長所**:
  * JupyterLab UI 資産と DOM 出力レンダラーを完全にバイパスするため、起動が高速・省メモリであり、JupyterLab ストリーム描画停滞の影響を構造的に受けない。
* **短所**:
  * `jupyterlite-pyodide-kernel` が行う IPython 初期化・`piplite` URL 解決・`matplotlib-inline`（SVG 出力含む）・トップレベル `await` の挙動を自前で等価再現し、デスクトップ版とのパリティを維持し続ける保守コストが発生する。

> [!TIP]
> **確定した移行戦略（第 7 章 決定 #1）**: まず **Phase 1 で方式 2-B（JupyterLab サービス API 直接駆動）＋ Phase 0 のカーネル側 stdout 上限** を実装し、「デスクトップ版との 100% パリティ」と「UI DOM 非依存」を最小コストで確立する。起動レイテンシや並列密度が実運用のボトルネックになった段階で、外部 API 契約を一切変えずに内部を **方式 2-A** へ置換（またはモード追加）する。

### 2.3 方式 2-B 実行ブリッジ拡張のパッケージングとプリロード完了同期（決定）

#### 1. パッケージング比較と決定: `packages/agent-bridge-extension` として独立分離

現行リポジトリでは、自前 JupyterLab 拡張は単一責務ごとに `packages/*`（`ai-copy-extension`, `preload-extension`, `host-drive-extension`）へ分離され、`package.json` の `build:ext` と `jupyter_lite_config.json` の `federated_extensions` で統合される構成になっている（事実）。実行ブリッジの配置について以下を比較し、**新規パッケージ `packages/agent-bridge-extension` としての分離**を決定する。

| 観点 | 案 A: `packages/agent-bridge-extension` として新規分離（決定） | 案 B: `packages/preload-extension` へ相乗り |
|---|---|---|
| **責務と依存の明確さ** | `preload-extension` は `@jupyterlab/notebook`（`INotebookTracker`）のみに依存し、プリロード・MEMFS 同期・stdout 上限に専念できる。実行ブリッジが必要とする `@jupyterlab/docmanager`（`IDocumentManager`）やセルモデル操作・セッション API を独立パッケージへ閉じ込められる。 | デスクトップ版の必須初期化拡張に `IDocumentManager` 依存とエージェント向けセル編集・実行制御ロジックが混入し、責務が肥大化する。 |
| **デスクトップ版への保守リスク** | エージェントレーン側の変更（セッション API 拡張等）が、デスクトップ版のプリロード／MEMFS 同期の安定性を壊すリスクを構造的に分離できる。 | プリロード改修とブリッジ改修が同一コードに絡み、回帰範囲が広がる。 |
| **将来の方式 2-A 移行・着脱性** | 将来方式 2-A へ移行した際、`jupyter_lite_config.json` から 1 行外すだけで完全に切り離せる。 | 既存拡張内から機能だけ剥がすリファクタが必要になる。 |
| **初期セットアップコスト** | パッケージ雛形追加＋`package.json` (`build:ext`)・`jupyter_lite_config.json` への 1 行追加のみで軽微。 | ファイル追加不要だが長期保守コストが高い。 |

#### 2. プリロード完了の待機方法（トースト監視からの脱却）

現行 `packages/preload-extension/src/index.ts` では、プリロード完了状態はクロージャ内の `preloadFinishedSessionIds`（L72）に閉じ込められており、外部へは DOM トースト `#sandbox-status-toast`（L310, L314）と `console.log` でしか通知されない（事実）。これを以下の明確な完了同期契約に改める。

1. **`preload-extension` 側での完了状態公開**:
   * `window.__JBOX_PRELOAD__` に軽量な状態オブジェクトを公開する（パッケージ間のビルド時相互依存を増やさない疎結合なインターフェース）。
   * 提供メソッド:
     * `waitForPreload(sessionId: string): Promise<PreloadResult>`: 対象 `sessionId` のプリロードが完了した時点で resolve する Promise を返す（既に完了済みなら即座に resolve、開始前なら待機用 deferred Promise を生成して保持）。`PreloadResult` には `{ sessionId, ok, pyodidePackages, piplitePackages, warnings, durationMs }` を格納する。
     * `getStatus(sessionId: string): PreloadResult | { status: 'pending' } | null`: 現在状態の同期参照。
   * あわせて完了時に `window.dispatchEvent(new CustomEvent('jbox:preload-complete', { detail: result }))` を発火する。
   * `runPreload` 内の `future.done.then(...)` / `.catch(...)` の両経路で必ず resolve し（警告・失敗時は `ok: false` と詳細を返す）、待機側が永遠にハングしないことを保証する。
   * カーネル再起動（`status === 'restarting' || status === 'autorestarting'`, L325）時には、当該 `sessionId` の Promise／状態をリセットし、再プリロード完了を正しく待てるようにする。
2. **`agent-bridge-extension` 側での待機**:
   * `docManager.open(notebookPath)` → `await nbPanel.sessionContext.ready` により `sessionId` を確定した直後、`await window.__JBOX_PRELOAD__.waitForPreload(sessionId)` を待つ。これにより、トースト文言変更・描画遅延・非表示タイミングに一切依存しない確定的なプリロード同期を実現する。

#### 3. デスクトップ版（窓あり）同梱時の露出に関する影響評価

デスクトップ版（Tauri 2 窓あり）とヘッドレス版は同一の `jupyterlite/` ビルドを共有するため、`packages/agent-bridge-extension` のアセットもデスクトップ版の WebView に同梱される。セキュリティ・UI・安定性の観点で評価すると、まず本拡張はネットワークポート・WebSocket・`window.postMessage` リスナー・Tauri IPC コマンド（`src-tauri/src/bridge.rs`）を一切新設せず、さらに Pyodide は独立した Web Worker 内で動作するためノートブック内の Python コードからメインスレッドの `window` オブジェクトへ直接到達する経路は存在しない（デスクトップ版は厳格 CSP と `on_navigation` / `on_new_window` により外部オリジン読み込みも遮断している）。これに加えて多層防御として、**ブリッジ公開を明示オプトイン制（例: ヘッドレス起動時のみ URL クエリ `?jboxAgentBridge=1`、または `EJS_SERVER_ONLY=1` かつ `EJS_AGENT_BRIDGE=1` 指定時に `server.rs` が `jupyter-lite.json` へ注入する設定フラグが真のときのみ `window.__JBOX_AGENT_BRIDGE__` を登録）**とし、通常のデスクトップ起動時は `activate()` が即座に return する設計とする。これにより、デスクトップ利用時には `window` へのブリッジ露出・DOM 操作・イベント購読・メモリ消費のすべてが実質ゼロとなり、セキュリティ境界にも利用者の操作体験にも影響を与えない。

### 2.4 ヘッドレスブラウザエンジンと強制停止の設計

* **エンジン選定**:
  * **Playwright WebKit**: 既存 CI (`tests/e2e/e2e_webkit.py`, `check_font_auto.py`, `check_network_block.py`) と同一で、Linux Tauri の WebKitGTK に近い挙動を検証できる。
  * **Playwright Chromium**: Windows Tauri の WebView2 (Chromium) と同系エンジンであり、プロセス安定性・メモリ制御に優れる。
  * ランナー実装上は Playwright の抽象層を使い、設定で `webkit` / `chromium` を切替可能にするのが合理的である。
* **無限ループ／ハング時の強制停止（重要なプラットフォーム制約）**:
  * **事実**: `RESULTS.md` Check 1 により、WebKitGTK 2.52.6 では `COEP: require-corp` 下でも `SharedArrayBuffer` が `undefined` であり、Pyodide はシングルスレッドで動作する。このため `SharedArrayBuffer` 前提の `pyodide.setInterruptBuffer()` による協調的割り込みは WebKit 系では期待できない。
  * **設計**: セル／ジョブタイムアウト到達時の確実な回収手段として、ランナーは**ブラウザコンテキスト／ブラウザプロセスの強制終了（`browser.close()` → タイムアウト後 `SIGKILL`）**および**紐づく `EJS_SERVER_ONLY=1` プロセスの終了**を行う。これにより、無限ループする非信頼コードでも確実にリソースを回収できる。

### 2.5 窓あり（Tauri アプリ内）と窓なし（ヘッドレス）の位置づけ

| 形態 | 主な利用者 | 役割・位置づけ | 制約・原則 |
|---|---|---|---|
| **窓なし（ヘッドレス）** | 外部エージェント（Hermes 等）、CI | **エージェント連携レーンの主実行形態**。ディスプレイ・Xvfb 不要。1 Run ごとに隔離環境を起動・検証・破棄する。 | 人間のデスクトップアプリ状態に一切干渉しない。 |
| **窓あり（Tauri アプリ）** | 人間の利用者 | **最終成果物の閲覧・対話編集・再実行の表面**。エージェントが検証済みの `.ipynb` を開いて確認・発展させる。 | エージェントが起動中アプリの WebView を乗っ取って実行することは**行わない**（`tauri-plugin-single-instance` の競合、人間の編集中ノートブックとの衝突、カーネル状態汚染を防ぐため）。 |

---

## 3. 結果返却と巨大出力制御

### 3.1 機械可読な返却スキーマ（`RunResult`）

エージェントが次の判断（合格報告／自己修正ループ／利用者への要約）を確定的に行えるよう、1 Run の結果を以下の構造化 JSON として返す。

```json
{
  "schema_version": "1.0",
  "run_id": "run_20261205_095900_a1b2c3",
  "status": "succeeded | cell_error | timeout | crash | infra_error",
  "timing": {
    "started_at": "2026-12-05T09:59:00.123Z",
    "finished_at": "2026-12-05T09:59:18.456Z",
    "preload_ms": 12400,
    "execution_ms": 5200,
    "sync_ms": 420,
    "total_ms": 18333
  },
  "environment": {
    "browser_engine": "webkit",
    "pyodide_version": "314.0.5",
    "preloaded_pyodide_packages": ["matplotlib", "pandas", "numpy"],
    "preloaded_piplite_packages": ["japanize-noto-sans-jp", "openpyxl"]
  },
  "notebook": {
    "input_path": "analysis.ipynb",
    "executed_path": "artifacts/executed/analysis.ipynb",
    "executed_sha256": "...",
    "nbformat": 4,
    "nbformat_minor": 5
  },
  "summary": {
    "total_cells": 6,
    "code_cells": 4,
    "executed_cells": 4,
    "failed_cells": 0,
    "generated_files_count": 2,
    "any_output_truncated": false
  },
  "cells": [
    {
      "index": 1,
      "cell_id": "cell-001",
      "cell_type": "code",
      "execution_count": 1,
      "status": "ok",
      "duration_ms": 840,
      "stdout": {
        "text": "rows=120\n",
        "bytes_total": 9,
        "bytes_returned": 9,
        "truncated": false,
        "truncation_layer": null,
        "full_artifact_ref": null
      },
      "stderr": {
        "text": "",
        "bytes_total": 0,
        "bytes_returned": 0,
        "truncated": false,
        "truncation_layer": null,
        "full_artifact_ref": null
      },
      "rich_outputs": [
        {
          "output_type": "display_data",
          "mime_types": ["image/png", "text/plain"],
          "text_plain": "<Figure size 800x400 with 1 Axes>",
          "artifact_refs": {
            "image/png": "artifacts/outputs/cell_01_out_00.png"
          },
          "size_bytes": 48210,
          "truncated": false
        }
      ],
      "error": null
    }
  ],
  "artifacts": [
    {
      "kind": "generated_file",
      "relative_path": "sales_summary.xlsx",
      "artifact_path": "artifacts/files/sales_summary.xlsx",
      "size_bytes": 14320,
      "sha256": "...",
      "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "change_type": "created"
    }
  ],
  "policy_audit": {
    "strict_enforced": true,
    "blocked_requests_count": 0,
    "blocked_requests": []
  }
}
```

#### 各出力種別の扱い

1. **`stdout` / `stderr`**: セル単位に分離して返却し、元の総バイト数・返却バイト数・切り詰め発生レイヤー（`kernel` / `notebook` / `api`）を明示する。
2. **リッチ出力（画像・HTML・表）**:
   * **実行済み `.ipynb` 本体**: 標準の `nbformat v4.5` の `outputs` として埋め込む（デスクトップ版でそのまま開いてグラフや DataFrame 表が見えるようにする）。
   * **JSON レスポンス側**: 画像（`image/png`, `image/svg+xml`）や巨大 `text/html` の生 Base64／生 HTML を JSON に直接インライン展開すると LLM コンテキストを即座に圧迫するため、**`artifacts/outputs/` 配下へファイル書き出ししてパス参照 (`artifact_refs`) と `text/plain` 抜粋のみを返す**。必要に応じてエージェントが画像ファイルを直接参照・Discord 添付できる。
3. **エラー（トレースバック）**:
   * `error` オブジェクトに `ename`（例外型）、`evalue`（メッセージ）、`traceback_raw`（元の行配列）、および `traceback_clean`（`packages/ai-copy-extension/src/prompt.ts` の `formatTraceback` と同様に ANSI エスケープシーケンス `\u001b\[[0-9;]*[a-zA-Z]` を除去した整形文字列）を格納する。
   * セルエラー発生時の挙動はリクエストオプション `stop_on_error`（既定 `true`）で制御し、未実行の後続セルは `status: "skipped"` として明示する。
4. **生成ファイル（MEMFS → Host 同期）**:
   * 実行前に隔離 `notebooks/` 内の全ファイルのパス・サイズ・SHA-256 のスナップショットを取り、実行完了および明示的な MEMFS→Host 同期後に再スキャンして `created` / `modified` ファイルを抽出する。
   * **既存制約への配慮（事実）**: 現行 `packages/preload-extension/src/index.ts` L233-270 の `_push_memfs_files` はカレントディレクトリ直下（`os.listdir(".")`）のみ対象かつ `MAX_SYNC_FILE_SIZE = 20 * 1024 * 1024`（20 MB 上限）であり、サブディレクトリ内の生成ファイルや 20 MB 超ファイルは同期されない。エージェントレーンでは同期対象外のファイル（20 MB 超過やサブディレクトリ）を検出した場合、無言で落とさず警告・同期方針（サブディレクトリ再帰同期の拡張は Phase 1/2 で対応）をレポートへ記録する。

### 3.2 巨大出力への多層キャップと「カーネル側 stdout 上限」との関係

`docs/archive/tauri-migration/RESULTS.md`（Large-output stress test）の実測により、以下の事実が判明している。

* `mid_text`（3,000 行 / ~290 KB）は 240 s で未完了、`stress_text`（30,000 行 / ~2.9 MB）は 600 s で未完了。
* 一方、`mid_figs`（matplotlib 図 10 枚）と `mid_table`（20,000×6 DataFrame の `head(1000)` HTML 表示）は ~15 s で完了。
* 同梱済み `overrides.json` の `maxNumberOutputs: 20` と `maxAutoOpenSizeMB: 20` は、複数出力アイテム数や巨大ファイル自動オープンは抑えるが、単一ストリーム出力の肥大化による停滞は防げない。

これに対し、**3 層の多層上限**を設計に織り込む。

| レイヤー | 役割 | 具体的な上限（既定案・設定可） | 超過時の挙動 |
|---|---|---|---|
| **第 1 層: カーネル側 stdout/stderr 上限（本命・フォロー項目 Phase B）** | Pyodide/IPython がフロントエンドへ大量のストリームメッセージを送出する**前**に遮断し、パイプライン停滞そのものを根絶する。 | 1 セルあたり `stdout` **512 KiB**、`stderr` **256 KiB**（`RESULTS.md` の提案レンジ 512 KiB〜1 MiB に準拠）。加えて高頻度 `write()` のバッファリング（例: 50 ms または 8 KiB ごとにフラッシュ）でメッセージ数を削減。 | 超過分を破棄し、末尾に 1 回だけ切り詰め通知（例: `\n... [truncated: per-cell stdout limit 512 KiB exceeded; N bytes dropped]\n`）を出力。`pre_run_cell` フックでセルごとにカウンタをリセット。 |
| **第 2 層: 実行済み `.ipynb` 永続化上限** | 巨大な画像・HTML を抱えた `.ipynb` が生成され、人間がデスクトップ版で開けなくなる事故を防ぐ。 | 単一リッチ出力 **5 MiB**、`.ipynb` 全体 **20 MiB**（`overrides.json` の `maxAutoOpenSizeMB: 20` と整合）。 | 超過した出力は `.ipynb` 内ではテキストプレースホルダへ置換し、生データは `artifacts/outputs/` 側へ逃がす（`truncated: true`, `truncation_layer: "notebook"`）。 |
| **第 3 層: エージェント向け JSON 応答上限** | LLM のコンテキスト長爆発を防ぐ。 | 1 セルあたりインライン `stdout`/`stderr` **16 KiB**（先頭 8 KiB + 末尾 8 KiB）、Run 全体インラインテキスト **64 KiB**。画像・巨大 HTML は原則インライン展開せず参照パスのみ。 | JSON 側には抜粋と `truncated: true`, `truncation_layer: "api"` を返し、第 1 層までの全文を `artifacts/logs/cell_XX_stdout.txt` に保存して `full_artifact_ref` で示す。 |

#### フォロー項目「カーネル側 stdout 上限（Phase B）」との関係

第 1 層のカーネル側上限は **エージェントレーン専用の独自実装にせず、デスクトップアプリ本体のフォロー項目 Phase B そのものとして `packages/preload-extension`（および将来の軽量ランナー共通初期化コード）に実装する**。理由は 3 つある。

1. 人間が使うデスクトップ版でも、`print()` 洪水によるノートブック停滞が同時に解消される。
2. エージェントレーンで「正常に完了した」ノートブックを人間がデスクトップ版で再実行したときの挙動が完全に一致する。
3. 第 2 層・第 3 層だけでは「実行完了までそもそも辿り着けない」問題（`RESULTS.md` の 290 KB 停滞）を防げないため、**Phase B はエージェントレーンの先行前提（Phase 0）** として位置づけるのが技術的に妥当である。

---

## 4. セッション分離と安全

### 4.1 同時実行の分離単位

エージェントレーンでは **「1 Run または 1 Session = 1 完全隔離サンドボックス」** を分離の最小単位とする。

```text
<agent_runs_root>/
  └── <run_id | session_id>/
        ├── data/                     <-- EJS_DATA_DIR に指定
        │     ├── config.json         <-- プリロード設定（明示指定または既定）
        │     ├── logs/app.log        <-- この Run / Session 専用の Rust サーバログ
        │     └── notebooks/          <-- この Run / Session 専用の隔離ワークスペース
        │           ├── <input.ipynb> (原本からの読み取り専用コピー)
        │           └── <staged input files...>
        └── artifacts/                <-- ランナーが収集する出力・実行済み ipynb・JSON レポート
              ├── run_result.json
              ├── executed/<input.ipynb>
              ├── outputs/cell_01_out_00.png
              └── files/<generated files...>
```

1. **OS プロセス・ポート・ファイルシステム分離**:
   * Run / Session ごとに一時ディレクトリ `<agent_runs_root>/<id>/data` を作成し、`EJS_DATA_DIR` に指定して `EJS_SERVER_ONLY=1` の Rust サーバを起動する。
   * **根拠**: `src-tauri/src/config.rs` L525-531 より、`EJS_DATA_DIR` は bootstrap `settings.json`・ポータブル・Documents のすべてに最優先する。ポートも `server.rs` L15-31 の空きポート自動探索で衝突しない。
   * **既存実装上の注意点（事実）**: `config.rs` L202 の `seed_initial_notebooks` は起動時に `welcome.ipynb` 他 5 ファイルを自動シードする。隔離環境の `notebooks/` にサンプルが混ざらないよう、Phase 0 でシード抑止の環境変数 `EJS_NO_SEED=1` を追加する。
2. **ブラウザ・WASM・ストレージ分離**:
   * Run / Session ごとに独立したヘッドレスブラウザインスタンス（または独立 `BrowserContext`）を起動し、終了時に破棄する。Pyodide の Python メモリ、MEMFS、IndexedDB、ServiceWorker 状態は異なる Run / Session 間で一切共有されない（同一 Session 内の継続範囲は第 5.3 章で規定）。
3. **同時実行数制御とリソース保護**:
   * Pyodide + ブラウザ 1 インスタンスあたり数百 MB 級のメモリを消費するため、ランナー側でバッチ Run と常駐 Session を合算した同時実行上限（既定 `max_concurrency = 2`、セッション同時上限 `max_sessions = 2`、設定可能）と、セッション TTL・一時ディレクトリの TTL 自動清掃を設ける。

### 4.2 作業ディレクトリと利用者データの分離

エージェントの作業領域と、人間の本番データディレクトリ（インストーラ版の `Documents/JupyterSandbox/notebooks/` やポータブル版の `exe横/data/notebooks/`）は **完全に分離** する。これはエージェント生成ノートブックだけでなく、**利用者が作成した既存ノートブックの訂正・実行確認用途でも例外なく適用する**。

* **Staging（隔離コピー・原本不干渉）**: 入力 `.ipynb`（利用者作成ノートブックを含む）と必要データファイルは読み取り専用入力として扱い、コピーのみを一時 `data/notebooks/` へ配置して実行・訂正する。Runner は入力元の原本ファイルに一切触れない（書き込み・リネーム・チェックポイント作成を行わない）。
* **Verify（検証）**: 全セル正常完了・エラーなし・`policy_audit.blocked_requests_count == 0` 等を検証する。
* **Artifact Return & Publish（成果物返却と明示的・非破壊書き戻し）**: 実行確認済みの訂正版／生成版ノートブックは既定で成果物（`artifacts/executed/<name>.ipynb`）として返却する。利用者の `notebooks/` 等への書き戻しは、**明示オプション（`--publish-to <dir>`）が指定された場合のみ、非破壊（既存ファイルと同名なら上書きせず連番／タイムスタンプ付与またはエラー拒否）**で行う。
* これにより、エージェントが試行錯誤で生成した中間ノートブックやエラー残骸で利用者の作業フォルダを汚すことや、利用者の原本ノートブックを誤って破壊する事故を構造的に防ぐ。

### 4.3 信頼境界（エージェントがローカル側にいる前提）

本設計では、**「エージェント本体（オーケストレータ）」と「エージェントが生成・実行する Python コード／外部入力データ」を明確に別の信頼レベルとして扱う**。

```mermaid
flowchart TB
    subgraph Host["ローカルホスト（信頼領域: ユーザー権限）"]
        User["利用者 (Discord / デスクトップアプリ)"]
        Agent["エージェント (Hermes / BlackClaw)"]
        Runner["Agent Runner (オーケストレータ)"]
        UserData["利用者本番 notebooks/"]
    end

    subgraph Sandbox["隔離実行レーン（非信頼コード実行領域: STRICT）"]
        RustSrv["一時 Rust サーバ (127.0.0.1 動的ポート)"]
        Browser["ヘッドレスブラウザ (外部通信全遮断)"]
        Pyodide["Pyodide WASM (LLM生成コード + 入力データ)"]
    end

    User <--> Agent
    Agent -->|"CLI / MCP (stdio)"| Runner
    Runner -->|"隔離コピー (EJS_DATA_DIR)"| RustSrv
    RustSrv <-->|"厳格CSP + Contents API (境界検証)"| Browser
    Browser <--> Pyodide
    Runner -.->|"検証合格時のみ明示的・非破壊配置"| UserData
```

* **なぜローカルエージェントから隔離する必要があるのか**:
  * LLM が生成した Python コードには、ハルシネーションによる破壊的コードや、入力データ（外部から受け取った CSV / Excel / PDF 等）に仕込まれた **間接プロンプトインジェクション** により「ホスト上の機密ファイルを読んで外部へ送信するコード」が混入するリスクがある。
  * したがって、エージェント本体がホスト側で動いていても、**コード実行そのものは必ず非信頼サンドボックス内に閉じ込める**必要がある。
* **ローカルループバック面（`127.0.0.1`）の防御**:
  * **現行コードの事実**: `src-tauri/src/contents.rs` L61 は `Access-Control-Allow-Origin: *` を返しており、認証トークンを持たない。
  * **エージェントレーンでの強化方針**:
    1. 外部エージェントとの通信表面には **CLI / MCP (stdio)** を基本採用し、そもそもローカル HTTP ポートを外部エージェント向けに開けない（第 5 章参照）。
    2. 将来ローカル HTTP API を提供する場合は、`127.0.0.1` 限定バインド（または Unix Domain Socket パーミッション `0600`）、起動ごとのランダム Bearer トークン、CORS 非許可（`Access-Control-Allow-Origin` を返さない）、`Host` ヘッダ検証を必須とする。
    3. 一時起動する Rust サーバ (`EJS_SERVER_ONLY=1`) は Run 終了と同時に即座に終了し、生存期間を最小化する。さらに将来的な硬化として、一時サーバの `/api/contents` にワンタイムトークン（`EJS_API_TOKEN`）を任意付与できる拡張余地を残す。

### 4.4 STRICT 隔離を破らない根拠

エージェント連携レーンが `docs/architecture/security-network-policy.md` の STRICT ポリシーを破らない根拠は以下の 4 層で担保される。

| 防御層 | デスクトップ版 (Tauri 2) | エージェントレーン（ヘッドレス） | STRICT 保証の根拠 |
|---|---|---|---|
| **1. HTTP サーバ CSP** | `server.rs` `add_static_headers` の厳格 CSP | **同一バイナリ (`EJS_SERVER_ONLY=1`) を無改造利用** | `connect-src` がローカルオリジン＋`blob:`/`data:` に厳密固定。外部 `fetch`/`pyfetch` 遮断は `tests/e2e/check_network_block.py` で実証済み。 |
| **2. ナビゲーション・サブリソース遮断** | Tauri `on_navigation` / `on_new_window`（※CSP 対象外サブリソースに残余ギャップあり） | Playwright `context.route("**/*", ...)` で許可リスト（`http://127.0.0.1:<port>/*`, `blob:*`, `data:*`, `about:blank`）以外の**全リクエストを強制 `abort()`** ＋ `popup` イベント即閉じ | Tauri 層の遮断と同等以上に、全サブリソース・ナビゲーションをブラウザ外縁で遮断。さらに遮断発生を `policy_audit.blocked_requests` として記録・監査できる。 |
| **3. ホスト FS 隔離** | Pyodide WASM + `contents.rs` `resolve_safe_path` | **同一機構** ＋ Run ごとの一時 `EJS_DATA_DIR` | Python から OS システムコール不可。ファイル I/O は隔離ディレクトリ内のみに物理限定。 |
| **4. 配布バイナリ非汚染** | STRICT 版に外部通信許可コードを含めない | オーケストレータは外部ツールとして分離 | デスクトップアプリ本体（Windows/Linux 配布物）のセキュリティ境界・バイナリ構造を一切変更しない。 |

> [!CAUTION]
> **STRICT 原則の境界線**: エージェントが Web 検索や Discord 通信・LLM API 呼び出しを行う場合、それらは必ず**サンドボックス外のエージェント層**で完結させ、取得済みの静的データのみをステージングファイルとしてサンドボックスへ渡すこと。サンドボックス内の Python に外部ネットワーク権限を与える抜け道は設けない。

---

## 5. 対象用途・Hermes 連携の表面・CLI セッション設計

### 5.1 対象とする 2 つの正式用途

本エージェント連携レーンは、以下の **2 つの用途を正式対象** として設計する。

1. **用途 A: エージェント生成ノートブックの検証・引き渡し**
   * 利用者の依頼（Discord 等）に基づき、エージェントが新規ノートブック草案を生成 → 隔離環境で一括実行（`run` / `sandbox_run_notebook`）→ エラー時は自己修正ループ → 全セル合格後に実行済み `.ipynb` と生成ファイル・グラフ画像を返却する。
2. **用途 B: 利用者が作成したノートブックの訂正・実行確認**
   * 利用者が手元で作成した既存 `.ipynb`（エラーを含むもの、Pyodide 環境で動かなくなったもの、グラフや集計の修正依頼など）を入力として受け取り、エージェントが隔離環境で実行確認・エラー原因特定・該当セルの訂正・再実行検証を行う。
   * **利用者ノートブック訂正における不変原則**:
     1. **原本不干渉**: Runner は入力ノートブックの**コピーを隔離環境で実行し、原本には一切触らない**。
     2. **成果物返却**: 訂正版は実行確認済みの成果物（`artifacts/executed/<name>.ipynb`＋検証結果 JSON＋生成ファイル）として返却する。
     3. **明示的・非破壊書き戻し**: 利用者の `notebooks/` への書き戻しは、明示オプション（`--publish-to <dir>`）が指定された場合のみ、**非破壊**（既存ファイルを上書きせず、別ディレクトリまたは衝突回避名で配置）で行う。
   * **CLI セッション型操作との親和性**: 利用者ノートブックの訂正では、前半セルのデータ読み込み・前処理を維持したまま「エラーの出たセルを書き換え、直したセルから先だけ再実行する」ワークフローが最も自然であり、第 5.3 章の CLI セッション型操作を Phase 1 から導入する直接の動機となる。

### 5.2 連携インターフェースの決定

| 候補 | 概要 | 長所 | 短所 | 適性 |
|---|---|---|---|---|
| **CLI（バッチ `run` + セル粒度 `session`、JSON stdout）** | `jbox-agent run <nb.ipynb> --json` および `jbox-agent session start/set-cell/run-cell/exec/close`。 | ・外部公開ポート不要（セッションは UDS `0600` のみ）<br>・バッチ実行はプロセス終了＝完全クリーンアップ、セッション実行はカーネル状態維持で高速反復<br>・Hermes のコマンド実行ツール・CI・手動デバッグすべてから即利用可能 | ・バッチ実行は毎回コールドスタート（10〜20 秒級）<br>・セッション実行は TTL・プロセス回収設計が必要 | **中核基盤として採用（Phase 1）** |
| **MCP サーバ（stdio）** | Model Context Protocol でバッチ型ツール（`sandbox_run_notebook` 等）を提供。内部は CLI／共通コアを呼ぶ。 | ・Hermes 等の MCP 対応エージェントが引数スキーマ・エラー構造をネイティブ認識<br>・`stdio` ならポート開放・CSRF リスクがゼロ<br>・ツール単位の承認・監査がしやすい | ・MCP クライアント前提（素のシェルや CI からは呼びにくい） | **Hermes 向け一次表面として採用（Phase 2）** |
| **ローカル HTTP API** | 常駐サーバが `POST /api/v1/runs` 等を提供。 | ・ウォームプール（事前起動済み隔離ブラウザ）で低レイテンシ化が可能<br>・非同期ポーリング／キャンセルが容易 | ・デーモン死活管理、Bearer 認証、CORS/CSRF 防御など運用・セキュリティ複雑度が増す | **保留（将来の高速化フェーズ向け）** |

#### 決定構成: 「コア CLI（バッチ＋Phase 1 セッション） + 薄い MCP (stdio) バッチラッパー」

1. **コア表面 = CLI（確定的な JSON 入出力契約、Phase 1）**: バッチ一括実行（`run`）とセル粒度セッション操作（`session *`）のすべてのロジックを CLI に集約する。
2. **Hermes 向け表面 = MCP (stdio) サーバ（Phase 2）**: コアを呼び出す薄いラッパーとして実装する。MCP 公開ツールは決定 #8 の通り、まず**バッチ Run 型**（`sandbox_run_notebook`, `sandbox_list_capabilities`, `sandbox_read_artifact`）に絞って安定化させ、セル粒度セッションツールの MCP 露出は Phase 2 後半〜Phase 3 の任意拡張とする。
3. **HTTP API の留保**: 外部エージェント向けの常駐 HTTP サーバは建てない。

### 5.3 Phase 1 CLI セッション契約と実装方式（決定）

#### 1. CLI セッション操作の契約

| コマンド | 入力 | 動作・出力（JSON） |
|---|---|---|
| `jbox-agent session start <nb.ipynb> [--input <file>...] [--ttl-idle 900] [--ttl-max 3600]` | 入力 `.ipynb`（読み取り専用コピー）、任意のデータファイル、TTL・エンジン設定 | 隔離 `EJS_DATA_DIR`・Rust サーバ・ヘッドレスブラウザ・専用ランナーデーモンを起動し、ノートブックを開いてプリロード完了まで待機。`session_id`、初期セル一覧（`index`, `cell_id`, `cell_type`）、ソケット状態、TTL 期限を返す。 |
| `jbox-agent session get-cells <session_id>` | `session_id` | 現在のノートブックのセル一覧（`index`, `cell_id`, `cell_type`, `source`, `execution_count`, 最終ステータス）を返す。 |
| `jbox-agent session set-cell <session_id> (--index N \| --cell-id ID) (--source TEXT \| --source-file PATH)` | 対象セル指定、差し替えソース | 隔離ノートブック上の対象セルのソースを差し替える（原本には一切触れない）。訂正前後のハッシュ／差分メタデータを返す。 |
| `jbox-agent session run-cell <session_id> (--index N \| --cell-id ID \| --from-index N \| --from-cell-id ID) [--stop-on-error]` | 対象セルまたは開始セル指定 | 現在のカーネル状態を維持したまま指定セル（または指定セル以降すべて）を順番に実行し、セル単位の構造化結果（`stdout`, `stderr`, `rich_outputs`, `error`, `duration_ms`）を返す。 |
| `jbox-agent session exec <session_id> (--code TEXT \| --code-file PATH)` | 任意の Python コード文字列 | ノートブックのセル配列を変更せずに、現在のカーネル状態上でアドホックなコード文字列（変数確認・型検査等）を実行し、構造化結果を返す。 |
| `jbox-agent session close <session_id> [--publish-to <dir>]` | `session_id`、任意の非破壊書き戻し先 | 明示的に MEMFS→Host 同期および `context.save()` を完了し、実行済み `.ipynb`・生成ファイル差分・最終検証レポートを `artifacts/` へ確定（`--publish-to` 指定時は非破壊配置）したうえで、全プロセス・ソケット・一時作業ディレクトリを破棄する。 |
| `jbox-agent session list` / `session gc` | なし | アクティブセッション一覧（PID・残り TTL・対象ノートブック）の表示、および異常終了で残った孤立セッションの強制回収。 |

#### 2. セッション状態の継続範囲・TTL・上限・後片付け仕様

* **状態の継続範囲**:
  * 同一セッション内では、Pyodide カーネルの Python 名前空間（定義済み変数・関数・`import` 済みモジュール）、Pyodide MEMFS 上のファイル、`execution_count`、および開いている隔離ノートブックモデル（`set-cell` による訂正内容を含む）が継続する。
  * 別セッションおよびバッチ `run` とはプロセス・メモリ・FS のすべてを完全分離し、状態を一切共有しない。
  * セルタイムアウト・ブラウザクラッシュ・カーネル致命異常が発生した場合、曖昧な状態を継続させずセッションを `terminated` として破棄し、明確なエラーコードと再開始ガイダンスを返す。
* **TTL（二段タイムアウト）**:
  * **アイドル TTL**: 既定 **15 分（900 秒）**（最終コマンド完了からの無通信時間、設定可）。
  * **絶対 TTL（最大寿命）**: 既定 **60 分（3,600 秒）**（`session start` からの経過時間、設定可）。
  * いずれかに到達するとランナーデーモンが自動的に終了・後片付けを実行する。
* **同時セッション数上限**:
  * 既定 **`max_sessions = 2`**。バッチ `run` と合算した総同時サンドボックス数 **`max_concurrency = 2`** の枠内でスロットロックにより制御し、上限超過時は即時エラー（`ERR_CONCURRENCY_LIMIT`）を返してメモリ枯渇を防ぐ。
* **終了時の後片付け**:
  * 明示 `close`・TTL 満了・`SIGTERM`/`SIGINT`・タイムアウト強制終了のいずれの経路でも、①ヘッドレスブラウザ（`browser.close()` → 猶予 3 秒後にプロセスグループへ `SIGKILL`）、②紐づく `EJS_SERVER_ONLY=1` Rust サーバプロセス、③通信ソケットファイルおよびセッションロックファイル、④隔離一時ディレクトリ `data/` を確実に破棄する。確定済み `artifacts/` は指定出力先（または TTL 清掃対象のランタイム成果物ディレクトリ）へ保持する。

#### 3. セッション実装方式の比較と決定（新規設計判断 #9）

##### (1) セッション保持プロセス（ランナーデーモン）の持ち方: 1 セッション = 1 専用デーモン

`session start` がセッション専用の常駐ワーカープロセス（`start_new_session=True` で独立プロセスグループ化）を起動し、そのプロセスが自身の `EJS_SERVER_ONLY=1` Rust サーバと Playwright ヘッドレスブラウザを直接所有する構成を採用する。単一の中央常駐デーモンで全セッションを束ねる方式に比べ、以下の利点がある。

* **故障隔離が完全**: 1 セッションの無限ループ・ブラウザ OOM・`SIGKILL` が他のセッションやバッチ `run` を巻き込まない。
* **無常駐原則**: アクティブセッションが 0 件のときはバックグラウンドプロセスも 0 件であり、OS 起動時のデーモン管理が不要。
* **回収の単純さ**: デーモン終了＝当該セッションのブラウザ・Rust サーバ・ソケットの一括消滅となる。

##### (2) CLI ⇔ セッションデーモン間の通信チャネル比較と決定

| 候補 | 概要 | STRICT の精神（ポート非開放） | 実装の単純さ | 異常終了時の回収 | 判定 |
|---|---|---|---|---|---|
| **(a) Unix ドメインソケット（UDS）上の JSON-lines（NDJSON）** | `<runtime_dir>/<short_id>.sock`（ディレクトリ `0700`・ソケット `0600`）で 1 行 1 JSON の要求／応答をやり取りする。 | **最高**: TCP ポートを一切開かない。OS カーネルのファイル権限で同一ユーザ以外を完全遮断し、ブラウザからの CSRF/SSRF・DNS Rebinding 経路が構造的にゼロ。 | **最高**: Python 標準ライブラリ `asyncio.start_unix_server` / `open_unix_connection` のみで外部依存ゼロ。双方向・逐次排他（1 セッション内 1 リクエスト直列化）・フレーミングが極めて簡潔。 | **高**: デーモン内 TTL タイマー＋子プロセスグループ掃討＋次回起動時/`gc` での PID 生存確認・`flock` による stale socket 自動回収が容易。 | **採用（Phase 1 決定）** |
| **(b) `127.0.0.1` ローカル HTTP + 起動ごとトークン** | 一時 TCP ポートへ HTTP サーバを立て、起動ごとに生成した Bearer トークンを状態ファイル経由で渡す。 | **中**: ループバック限定＋トークンでも不要な TCP リッスン面が増え、CORS/Host 検証・トークンファイル保護の実装と監査が必要。 | **中**: HTTP サーバ層・認証ミドルウェア・ヘッダ検証の実装量が増える。 | **中〜高**: ポート解放は OS 任せだが、トークン・状態ファイルの残骸管理が必要。 | 不採用（将来 Windows 対応時の候補） |
| **(c) 状態ファイル + 名前付きパイプ（FIFO）** | リクエスト用・応答用 FIFO と JSON 状態ファイルを組み合わせて通信する。 | **高**: TCP ポートを開かない。 | **低**: FIFO は単方向のため送受信 2 本管理・クライアント途中切断時の `SIGPIPE`/EOF ブロック・複数呼び出しの競合制御が煩雑で壊れやすい。 | **低**: 孤立 FIFO でクライアントが永久ブロックする事故が起きやすい。 | 不採用 |

##### (3) 異常終了回収と将来クロスプラットフォーム方針

* **ソケットパス長対策**: Linux の `AF_UNIX`（`sun_path` 108 バイト上限）を避けるため、ソケットは `$XDG_RUNTIME_DIR/jbox-agent/<short_id>.sock`（未設定時は `/tmp/jbox-agent-<uid>/<short_id>.sock`、必ずモード `0700` で作成・所有者検証）へ配置する。
* **異常終了・孤立リソース回収**:
  1. デーモン起動時にセッションロックファイルへ排他ロック（`fcntl.flock`）を取得し、`pid`・`started_at`・`child_pids`・`workdir`・`socket_path` をメタデータ JSON へ記録する。
  2. デーモンはアイドル TTL・絶対 TTL に加え、任意オプション `--watch-pid <pid>` 指定時は親プロセスの終了（`kill(parent_pid, 0)` 失敗）を検知して自動終了する。
  3. 強制終了（`SIGKILL` 等）でデーモンが異常終了した場合でも、後続の `session start` / `session list` / `session gc` がロック解放・PID 不在を検知し、残存子プロセス・孤立ソケット・一時 `data/` を自動回収する。
* **Windows 対応（将来課題）**: Phase 1 の実行環境は Linux（および macOS 等の POSIX）を対象とし、Windows ネイティブ対応は Phase 1 の必須条件としない。ただし CLI とデーモン間の通信層は `SessionTransport` 抽象インターフェースとして分離しておき、将来 Windows 対応が必要になった際に **Windows Named Pipe** または **`127.0.0.1` + ランダム Bearer トークン（CORS 全面禁止・Host 厳格検証）** へ差し替えられる設計とする。

### 5.4 利用者の既存資産（BlackClaw / HermesBot、Discord 指示系統、i-cag）との接続点と整理

> [!NOTE]
> **事実と推測の境界明示**: 本リポジトリ（`jupyter-sandbox`）内に `BlackClaw`、`HermesBot`、`i-cag` のソースコードや仕様書は存在しない（リポジトリ全体検索で確認済み）。以下の整理は、設計ブリーフで示された事実（「Hermes Agent 相当が利用者の環境で BlackClaw / HermesBot として Discord 経由の指示系統で動いている」「既存資産として i-cag がある」）を前提とした**アーキテクチャ上の接続設計と責務切り分けの提案**であり、既存資産側の正確な内部仕様・プロトコルは実装着手前に利用者側で確認する必要がある。

#### 1. BlackClaw / HermesBot ＋ Discord 指示系統との接続フロー

```mermaid
sequenceDiagram
    autonumber
    participant User as 利用者 (Discord)
    participant Bot as BlackClaw / HermesBot
    participant MCP as JupyterSandbox Agent Lane (MCP/CLI)
    participant Box as 隔離 Pyodide 実行環境

    User->>Bot: 依頼（例: データ分析ノートブック作成＋添付CSV）
    Bot->>Bot: ノートブック草案 (.ipynb) を生成
    loop 検証・自己修正（最大 N 回）
        Bot->>MCP: sandbox_run_notebook(ipynb, input_files)
        MCP->>Box: 隔離起動・全セル実行・STRICT 監視
        Box-->>MCP: 実行済み .ipynb + 出力 + artifacts + policy_audit
        MCP-->>Bot: RunResult JSON
        alt cell_error または期待出力不一致
            Bot->>Bot: traceback_clean / stdout を読みコードを修正
        end
    end
    Bot-->>User: 実行確認済み .ipynb + グラフプレビュー画像 + 要約報告
    Note over Bot,User: オプションでローカル受け渡しフォルダへ非破壊配置
```

* **接続点**:
  * **入力**: Discord から受け取った指示と添付データ（CSV / Excel 等）を、HermesBot が草案 `.ipynb` とともに `sandbox_run_notebook` へ渡す。
  * **自己修正ループ**: エラー時に `RunResult.cells[].error.traceback_clean` と `stdout`（および同梱パッケージ一覧 `sandbox_list_capabilities`）を参照して、Pyodide 固有の制約（未同梱ライブラリ、メモリ上限等）も含めて自律修正する。
  * **出力**: 検証合格した `artifacts/executed/<name>.ipynb`（グラフ・表の出力が埋め込み済み）と、Discord 上で即座に視認できるプレビュー画像（`artifacts/outputs/*.png`）を利用者へ返す。利用者は受け取った `.ipynb` を手元の `JupyterSandbox`（Windows / Linux）でそのまま開いて再現・追加編集できる。

#### 2. `i-cag` 等との重なり・違いの整理（推測を含む確認枠組み）

`i-cag` の具体仕様はリポジトリ外にあるため、重なり得る領域と `JupyterSandbox` エージェントレーン固有の責務の違いを以下の観点で切り分ける。

| 観点 | 汎用エージェント基盤側（BlackClaw / HermesBot / i-cag 想定） | JupyterSandbox エージェントレーン（本設計） | 責務分離の原則 |
|---|---|---|---|
| **得意領域・責務** | 会話管理、Discord I/O、タスク分解、LLM 呼び出し、一般的なコード実行・ツール連携（*推測を含む*） | **JupyterSandbox（Pyodide WASM・完全オフライン・同梱 wheel 構成）との 100% 互換実行と `.ipynb` 成果物検証** | 汎用実行器で代替せず、「JupyterSandbox 実機互換の検証器」として特化する。 |
| **セキュリティ保証** | ホスト／外部 API 連携を含むエージェント権限で動作 | **STRICT 完全オフライン隔離**（外部通信 0、ホスト FS 非到達） | 非信頼 Python コード実行の最終防波堤を担う。 |
| **成果物の単位** | チャット応答、スクリプト、汎用ファイル | **実行確認済み `.ipynb`（出力埋め込み済み）＋ 同期生成ファイル ＋ 構造化検証レポート** | 利用者がデスクトップ版 JupyterSandbox で開いてそのまま動くことを品質基準とする。 |
| **接続の疎結合度** | MCP クライアント／CLI 呼び出し元 | 独立した CLI / MCP (stdio) ツール | 既存資産側のコードへ JupyterSandbox 内部知識を持ち込まず、標準的なツール境界で接続する。 |

---

## 6. 段階計画

最小の実証（PoC）から実用化・最適化までを 4 段階に分けて進める。各段階は前段階の合格条件を満たしてから次に進む。

### Phase 0: 共通前提の整備（フォロー項目 Phase B ＋ シード制御）

* **目的**: ヘッドレス実行でもデスクトップ版でも停滞の原因となる `stdout` 洪水を根絶し、隔離起動時のノイズを除く。
* **主な作業**:
  1. `packages/preload-extension/src/index.ts` にカーネル側 `stdout`/`stderr` バイト上限（既定 512 KiB / 256 KiB per cell）＋フラッシュ間引き＋切り詰め通知＋`pre_run_cell` リセットを実装。
  2. `src-tauri/src/config.rs` にシード抑止オプション（例: `EJS_NO_SEED=1`）を追加。
* **検証方法**:
  * `RESULTS.md` の `mid_text`（3,000 行）と `stress_text`（30,000 行 / ~2.9 MB）を再現実行。
  * 既存テスト全実行（`cargo test`, `npm run test:js`, `tests/test_wheels.py`, `tests/e2e/e2e_webkit.py`, `check_font_auto.py`, `check_network_block.py`）。
* **合格条件**:
  * `stress_text` + 後続マーカーセルが **30 秒以内** に完走し、切り詰め通知が出力され、マーカーセルの出力が確認できること。
  * 既存回帰テストが **100% PASS** すること。

### Phase 1: 最小実証 PoC（バッチ＋セッション型ヘッドレス実行 CLI と公式ドキュメント整備）

* **目的**: UI DOM 操作なしで「入力 `.ipynb` → 隔離 Pyodide 実行 → 構造化 JSON + 実行済み `.ipynb` + 生成ファイル」の一気通貫、**CLI セル粒度セッション操作による利用者ノートブック訂正フロー**、および**機械可読な公式ドキュメント整備**を確立する。
* **主な作業**:
  1. **実行ブリッジ拡張とプリロード完了同期**:
     * 新規パッケージ `packages/agent-bridge-extension`（方式 2-B、オプトイン有効化: `docManager` / `sessionContext` / セル参照・差し替え / `kernel.requestExecute` + 明示的 `_sandbox_push_memfs_files()` 完了待ち + `context.save()`）を実装し、`package.json`・`jupyter_lite_config.json` へ統合。
     * `packages/preload-extension` に `window.__JBOX_PRELOAD__`（`waitForPreload(sessionId)` Promise と `jbox:preload-complete` CustomEvent）を追加し、トースト監視を廃止。
  2. **ランナー CLI（Python + Playwright、`uv` 管理）の実装**:
     * **バッチ実行 (`run`, `capabilities`)**: 一時 `EJS_DATA_DIR` 作成（入力コピー・原本不干渉）→ `EJS_SERVER_ONLY=1` 起動 → Playwright 起動（`context.route` 許可リスト遮断＋`popup` 拒否、`webkit`/`chromium` 切替可）→ ブリッジ経由実行 → `RunResult` JSON と `artifacts/` 生成（`--publish-to` 明示時のみ非破壊配置）→ プロセス強制終了・後始末。
     * **セル粒度セッション操作 (`session start / get-cells / set-cell / run-cell / exec / close / list / gc`)**: 1 セッション = 1 専用ランナーデーモン + Unix ドメインソケット（`0600`）上の JSON-lines（第 5.3 章）。アイドル／絶対 TTL、同時セッション数上限、異常終了回収を実装。
  3. **正式成果物ドキュメントの作成（Phase 1 必須成果物）**:
     * **API ドキュメント**（例: `docs/agent-lane/api-reference.md`）: Runner CLI の全コマンド体系（バッチ＋セッション）、セッション契約（状態継続範囲・TTL・同時上限・後片付け）、`RunResult` およびセッション応答 JSON スキーマ、エラーコード一覧と上限仕様（タイムアウト・3 層 stdout/stderr・`.ipynb`・JSON 切り詰め）。
     * **エージェント向けガイド（スキル的ドキュメント）**（例: `docs/agent-lane/agent-guide.md`）: 生成→実行→自己修正→検証のループ手順、利用者ノートブック訂正用途のセッション手順（コピー実行→エラー特定→`set-cell`→訂正セル以降の再実行→`close`）、禁止事項（原本や利用者 `notebooks/` への直接書き込み、サンドボックス内からの外部通信・`pip` 試行、無制限 `print` 等）。
* **検証方法**:
  1. 同梱サンプル 5 本（`welcome.ipynb`, `01`〜`04`）を CLI バッチ（`run`）で一括実行。
  2. 意図的エラーノートブック（`ZeroDivisionError`, `ImportError`）の実行。
  3. 外部通信試行ノートブック（`pyfetch("https://example.com")`）の実行。
  4. 無限ループノートブック（`while True: pass`）のタイムアウト回収テスト。
  5. `stress_text` ノートブックの実行。
  6. 日本語グラフ生成ノートブック（`02_japanese_graph.ipynb` 相当）の PNG/SVG artifact 抽出確認。
  7. **CLI セッション操作テスト**: `session start` → セル実行（変数定義）→ 後続セル／`exec` で変数継続確認 → `set-cell` でセル訂正 → 訂正セル以降の再実行 → `session close` で成果物確定・後片付け、および短縮 TTL 満了・強制終了時の孤立プロセス／ソケット回収確認。
  8. **利用者ノートブック訂正フローテスト**: エラーを含む利用者ノートブックに対し、コピー実行でエラー検出 → `set-cell` で訂正 → 再実行合格 → 成果物返却までを通し、原本の SHA-256・mtime が一切変化していないこと、および `--publish-to` が既存ファイルを上書きせず非破壊であることを確認。
  9. **ドキュメント整合検証**: API ドキュメント記載のコマンド例・JSON スキーマ・エラーコードが実 CLI の出力と一致し、エージェント向けガイドに生成・訂正手順と禁止事項が網羅されていることを確認。
* **合格条件**:
  * サンプル 5 本すべて `status == "succeeded"`、実行済み `.ipynb` に出力が保存され、`sample_sales.csv` / `sample_memo.txt` が `artifacts[]` に検出されること。
  * エラーノートブックで `status == "cell_error"` と構造化 `ename` / `evalue` / `traceback_clean` が返ること。
  * 外部通信試行が成立 0 件で遮断され、`policy_audit.blocked_requests_count >= 1` として記録されること。
  * 無限ループがタイムアウト＋5 秒以内に回収され、残存ブラウザ／Rust サーバプロセスが 0 であること。
  * **CLI セッション操作の一連（開始→セル実行→訂正→再実行→終了）が通り**、セッション内でカーネル状態が継続し、終了後・TTL 満了後に残存ブラウザ／Rust サーバ／ソケット／一時作業ディレクトリが 0 であること。
  * **訂正フロー**: エラーを含む利用者ノートブック → コピー実行でエラー検出 → セル訂正 → 再実行で合格 → 成果物返却、かつ**原本が無変更（SHA-256 一致・mtime 無変更）**であること（`--publish-to` 指定時も非破壊であること）。
  * 利用者の既存データディレクトリが（明示 `--publish-to` 以外で）1 バイトも変更されないこと。
  * **公式ドキュメント合格条件**: API ドキュメントおよびエージェント向けガイドが正式成果物として作成され、実 CLI のコマンド・スキーマ・エラーコード・上限仕様と矛盾がないこと（第 9 章で指摘した Colab MCP の弱点＝文書化不足を構造的に回避する品質ゲート）。

### Phase 2: 実用化（MCP 接続・並列分離・受け渡し整備）

* **目的**: Hermes（BlackClaw / HermesBot）から実運用ツールとして安全・安定に呼び出せる状態にする。
* **主な作業**:
  1. Phase 1 CLI を包む **MCP サーバ（stdio）**（バッチ Run 型先行: `sandbox_run_notebook`, `sandbox_list_capabilities`, `sandbox_read_artifact`）を実装。
  2. 同時実行セマフォ（既定 `max_concurrency = 2`、Run と Session の合算制御）、一時ディレクトリ TTL 自動清掃、第 2 層（`.ipynb` 20 MiB 上限）・第 3 層（JSON トークン節約切り詰め）を完成。
  3. `preload-extension` の MEMFS 同期におけるサブディレクトリ対応または明示的警告の整備。
  4. MCP / Discord ワークフロー向けの安全な受け渡し（非破壊 `--publish-to` 連携およびプレビュー画像添付手順）を整備し、API ドキュメント・エージェント向けガイドを MCP 対応版へ更新。
* **検証方法**:
  * MCP クライアント（または Hermes テスト接続）から「草案生成 → 意図的エラー → 自己修正 → 再実行合格 → 実行済み `.ipynb` とグラフ画像取得」の E2E ループを実行。
  * 3 本の異なるノートブック（同名ファイル生成を含む）を並列実行し、相互非干渉を確認。
  * 生成された実行済み `.ipynb` をデスクトップ版 `JupyterSandbox` で開き、表示・再実行を確認。
* **合格条件**:
  * 並列実行でファイル・変数・出力の混線が 0 件であること。
  * 自己修正ループが人手介入なしで完走し、生成された `.ipynb` がデスクトップ版でエラーなく閲覧・再実行できること。
  * MCP ツール呼び出しで外部ポートが一切開放されないこと。

### Phase 3: 最適化（任意・実測で必要と判断した場合のみ）

* **目的**: コールドスタート時間や同時実行密度を改善する。
* **主な作業**:
  1. 実行エンジンを方式 2-A（JupyterLab UI 抜きの専用ランナー HTML + raw Pyodide/IPython）へ置換または切替対応。
  2. 必要に応じてウォームブラウザコンテキストプール（事前ロード済み・未実行の待機コンテキスト、1 Run 使用後は必ず破棄）を導入。
* **検証方法**:
  * Phase 1・Phase 2 の全検証スイートを無変更で再実行（契約・挙動パリティ検証）。
  * 起動〜初回セル完了までのレイテンシ計測。
* **合格条件**:
  * Phase 1・Phase 2 の全合格条件とデスクトップ版パリティ（日本語フォント自動登録・`piplite`・トップレベル `await`・MEMFS 同期）を維持したまま、コールドスタート時間を大幅に短縮できること。

---

## 7. 決定事項（承認済みアーキテクチャ判断）

2026-12-05 に利用者（のぶひこ）により初版の判断分岐 #1〜#8 が推奨どおり承認された（#8 は CLI セル粒度セッションの Phase 1 導入へ修正）。あわせて本改訂で新規設計判断 #9・#10 を確定し、以下の 10 項目を実装の基準となる **決定事項** とする。

| # | 判断項目 | 決定内容 | 状態 | 決定理由・補足 |
|---|---|---|---|---|
| **1** | **Phase 1 の実行エンジン方式** | **方式 2-B（JupyterLab サービス API 直接駆動）で開始**し、必要時に方式 2-A（軽量 UI レス HTML）へ移行 | 承認確定 (2026-12-05) | `jupyterlite-pyodide-kernel 0.8.5`・IPython・`piplite`・`preload-extension` の挙動をデスクトップ版と 100% 一致させたまま最小工数で PoC に到達できる。API 契約を分離しておけば後から 2-A へ差し替え可能。 |
| **2** | **ランナーの実装言語・配置** | **リポジトリ内の独立ツール（Python + Playwright、`uv` 管理）** | 承認確定 (2026-12-05) | 既存の `tests/e2e/*.py`・`pyproject.toml`/`uv`・MCP Python SDK と資産が統一され、デスクトップ配布バイナリ (`src-tauri/`) を肥大化させない。 |
| **3** | **既定のヘッドレスブラウザ** | **設定切替可能**（CI・基本検証は WebKit、Windows WebView2 互換確認で Chromium 併用） | 承認確定 (2026-12-05) | 既存 E2E (`tests/e2e/`) と CI 資産を活かしつつ、Windows 利用者向けの WebView2 (Chromium) 系挙動差異も検証できる。 |
| **4** | **連携表面の優先順位** | **コア CLI 先行（Phase 1）→ 薄い MCP (stdio) 追加（Phase 2）**（HTTP は保留） | 承認確定 (2026-12-05) | CLI があれば CI・単体テスト・シェル系エージェントから即座に検証でき、その上に MCP (stdio) を被せるだけで Hermes 連携とセキュリティ（ポート非開放）を両立できる。 |
| **5** | **検証済みノートブックの受け渡し方法** | **成果物（artifacts）返却を既定とし、原本不干渉・`notebooks/` 書き戻しは明示 `--publish-to` のみ非破壊** | 承認確定 (2026-12-05) | 暗黙のファイル書き込みによる利用者フォルダ汚染・原本破壊を防ぎつつ、生成用途・訂正用途・Discord 添付型・ローカル引き渡し型のすべてに安全に対応できる。 |
| **6** | **将来の 2 バリアント化（STRICT / CONFIGURABLE）との関係** | **エージェントレーンは常に STRICT 固定**（外部データ取得はエージェント側で実施し、静的ファイルとして渡す） | 承認確定 (2026-12-05) | LLM 生成コードの自動実行は人間実行以上にプロンプトインジェクションによる情報漏洩リスクが高いため、サンドボックス内部の通信遮断は常に維持する。 |
| **7** | **既存資産（BlackClaw / HermesBot / i-cag）との接続仕様** | **MCP (stdio) ツール登録を第一候補（次点 CLI スキル登録）** | 承認確定 (2026-12-05) | 既存資産側の MCP 対応状況に応じて A または B を選択する（コア CLI 設計によりどちらにも即対応可能）。 |
| **8** | **ツール粒度（バッチ Run 型 vs セル粒度セッション型）** | **MCP はバッチ Run 型（`sandbox_run_notebook`）先行のまま、CLI にはセル粒度セッション型操作を Phase 1 から導入**（MCP へのセル粒度展開は Phase 2 後半〜3 の任意拡張） | 承認＋修正確定 (2026-12-05) | 利用者ノートブックの訂正用途では「直したセルから先の再実行」が自然であり、CLI セッションで Phase 1 から実用価値を確保する。一方、MCP 表面は動的登録・クライアント差異の複雑さを避けてバッチ型で先に安定化させる。 |
| **9** | **Phase 1 CLI セッションの実装方式** | **1 セッション = 1 専用ランナーデーモン ＋ Unix ドメインソケット（`0600`）上の JSON-lines（NDJSON）**（Windows 対応は将来課題） | 新規決定 (2026-12-05) | TCP ポートを一切開かない STRICT 精神、標準ライブラリのみでの実装単純さ、セッション単位の故障隔離と TTL・異常終了時の確実回収を両立する（第 5.3 章）。 |
| **10** | **方式 2-B 実行ブリッジのパッケージングとプリロード同期** | **新規パッケージ `packages/agent-bridge-extension` として分離（オプトイン有効化）**＋`preload-extension` から `window.__JBOX_PRELOAD__`（Promise + CustomEvent）を公開 | 新規決定 (2026-12-05) | `preload-extension` の単一責務・デスクトップ安定性を守り、DOM トースト依存を排除しつつ、デスクトップ同梱時の露出と影響を実質ゼロに抑える（第 2.3 章）。 |

---

## 8. 棄てた候補と理由

設計検討の結果、以下は採用しない（棄却する）方針とした。

1. **ホスト OS のネイティブ Python（`nbconvert --execute` / `papermill`）による実行**
   * **棄却理由**: 最大の価値である WASM サンドボックス隔離を根底から破るため。また、C 拡張依存やオンラインパッケージに依存するコードが通ってしまい、利用者のオフライン `JupyterSandbox`（Pyodide `314.0.5`）で動く保証にならない。
2. **Jupyter カーネルプロトコル（WebSocket `/api/kernels/<id>/channels`）の実装・直接接続**
   * **棄却理由**: 現行 `src-tauri/src/server.rs`（`tiny_http`）にカーネル層・WebSocket 層が存在せず、ブラウザ内 Pyodide への WS ブリッジ実装コストが過大。エージェントのバッチ検証用途に対してもステートフルかつ低水準すぎ、出力上限制御やセッション後始末の複雑さだけが増す。
3. **Gate A ハーネス（`tests/e2e/e2e_webkit.py` の DOM クリック・キーボード操作）のそのままの本番流用**
   * **棄却理由**: UI 構造やフォーカスに依存して壊れやすく、「UI 非依存の実行 API」を満たさない。また JupyterLab の出力レンダリング経路を通るため `stdout` 洪水停滞を踏み、リッチ出力やトレースバックの機械可読抽出にも適さない。
4. **起動中の Tauri デスクトップアプリ（窓あり WebView）への相乗り実行**
   * **棄却理由**: 利用者の作業中ノートブックやカーネル状態と競合し、`tauri-plugin-single-instance`・GUI セッション有無に引きずられる。セッション分離と再現性を維持できない。
5. **利用者の本番 `notebooks/` ディレクトリ上での直接実行（隔離なし）**
   * **棄却理由**: `packages/preload-extension/src/index.ts` が親ディレクトリ配下の非 `.ipynb` ファイルを一括 pull/push する仕様上、同時実行時のファイル混線・利用者データの上書き・失敗時の残骸残留を避けられない。
6. **Rust サーバ (`src-tauri/`) 本体へのヘッドレスブラウザ管理・ジョブキューの直接組み込み**
   * **棄却理由**: デスクトップ配布バイナリ（Windows / Linux）に Playwright やブラウザライフサイクル管理の責務が混入し、攻撃面積・依存関係・保守コストが不要に膨らむ。既存の `EJS_SERVER_ONLY=1` を疎結合な部品として外から束ねる方が、配布物の軽量さと STRICT 保証を両立できる。

---

## 9. 参考事例: Google Colab MCP Server との比較と取り込み方針

外部先行事例として、Google 公式のオープンソース MCP サーバである **Colab MCP Server** の設計を分析し、本製品（`JupyterSandbox`）の前提との差異を明確にした上で「借りる価値のある部分」と「借りられない部分」を整理する。

### 9.1 事例概要（公開情報に基づく事実）

出典: Google Developers Blog の発表記事、公式リポジトリ `github.com/googlecolab/colab-mcp`（Apache-2.0）、および複数の二次情報源によるツール仕様・運用分析。

* **起動・通信形態**: ローカル環境で `uvx git+https://github.com/googlecolab/colab-mcp` により **stdio トランスポートの MCP サーバ**（設定名 `colab-proxy-mcp`）を起動する。
* **アーキテクチャ（Session Proxy 方式）**: ローカルの MCP サーバが、利用者のブラウザで開かれている Google Colab セッションへ WebSocket プロキシ経由で橋渡しする。ノートブック操作ツールの実体は Colab フロントエンド側が提供する。
* **動的ツール登録**: ノートブック操作ツールはブラウザ接続確立後に MCP の `notifications/tools/list_changed` で動的に解放される。そのため MCP クライアント側に `list_changed` 対応とローカル実行が前提となる（対応例: Gemini CLI、Claude Code、Windsurf）。
* **ツール設計（セル粒度・`cellId` 指定）**:
  * `open_colab_browser_connection`: ブラウザセッションへ接続し操作ツールを解放
  * `add_code_cell` / `add_text_cell`: コード／マークダウンセルの追加
  * `get_cells`: セル一覧（内容・出力を含む）の読み取り
  * `run_code_cell`: `cellId` 指定での単一セル実行（旧名 `execute_cell`）
  * `update_cell` / `delete_cell` / `move_cell`: セルの編集・削除・移動
  * （※二次情報源によれば、GPU 割り当てを行う `change_runtime` は上流で後に削除された）
* **成果物と協調モデル**: ブラウザ上のライブノートブックをエージェントが直接操作するため、利用者は作業を目視でき、いつでも手動で引き継げる。「クラウド上に残る再現可能なノートブックそのものが成果物」という位置づけである。
* **二次情報源で指摘されている弱点**:
  * ツールの出力スキーマが十分に文書化されておらず、結果形式が機械処理しにくい。
  * ブラウザ未接続時などのエラー回復ガイダンスが弱い。

### 9.2 本製品（JupyterSandbox）との前提差異

両者は「MCP 経由でエージェントがノートブックを操作・実行し、再現可能なノートブックを成果物とする」方向性で近いが、動作前提が根本的に異なる。

| 比較軸 | Google Colab MCP Server | JupyterSandbox エージェントレーン（本設計） |
|---|---|---|
| **実行基盤** | クラウド VM（オンラインの Google Colab ランタイム） | ローカル PC 上の **Pyodide (`314.0.5`) WASM**（ブラウザ／WebView 内） |
| **ネットワーク / 隔離** | オンライン必須・Google アカウント必須・`pip` による外部パッケージ取得を許容 | **完全オフライン・STRICT 隔離**（外部通信遮断、ホスト FS 非到達、同梱 wheel のみ） |
| **ブラウザ常駐要件** | 利用者がブラウザタブを開いて接続することが前提（Session Proxy） | **窓なし（ヘッドレス）自動起動・自動破棄が必須要件**。デスクトップアプリの起動常駐を前提にできない |
| **人間との協調・引き継ぎ** | 同一ライブセッション上で目視・リアルタイム手動引き継ぎ | 隔離レーンで検証完了した **実行済み `.ipynb` + 生成ファイル** をローカル／Discord 経由で引き渡し、人間は窓ありアプリで開いて引き継ぐ |
| **出力契約と巨大出力対策** | 出力スキーマの文書化が弱く、未接続時の回復ガイダンスも限定的と指摘あり | **`RunResult` JSON スキーマを明示仕様化**し、カーネル側 `stdout` 上限（Phase B）を含む 3 層切り詰めと `policy_audit` を必須組み込み |
| **セッション分離** | 1 ライブブラウザタブへ接続 | **1 Run = 1 一時 `EJS_DATA_DIR` + 1 隔離 Rust サーバ + 1 ヘッドレスブラウザ** で並列実行も完全分離 |

### 9.3 借りる価値のある部分と本設計への取り込み方

1. **「操作されるノートブックそのものが成果物」というモデル**
   * 単なるコード片やテキスト回答ではなく、利用者がそのまま開いて再現・手動編集へ引き継げる `.ipynb` を第一級成果物とする思想は、本製品のゴール（「実行確認済みノートブックを利用者に渡す」）と完全に合致する。本設計ではこれを「実行済み `.ipynb`（出力・グラフ埋め込み済み）＋生成ファイル＋構造化検証レポート」のセットとして具体化している（第 3 章）。
2. **ローカル stdio で動く薄い MCP ブリッジ構成**
   * `uvx` 等でローカルに stdio の MCP サーバを軽く立てる構成は、ポート開放・認証トークン・CORS/CSRF の問題を根本回避できる点で合理的である。本設計の第 5.2 章で採用した「コア CLI + 薄い MCP (stdio) ラッパー」の裏付けとなる。
3. **セル粒度の操作面（安定した `cell_id` と編集・単体／範囲実行）**
   * バッチ実行（`run` / `sandbox_run_notebook`）は完全隔離と相性が良い一方、利用者が作成したセル数の多いノートブックで途中の 1 セルだけ訂正し、直したセルから先を再実行したい場合に毎回コールドスタートからやり直すオーバーヘッドが生じる。
   * 本設計では決定 #8（第 7 章）の通り、**まず CLI において Phase 1 から隔離セッション型のセル粒度操作（`session start / get-cells / set-cell / run-cell / exec / close`、`index` および nbformat 4.5 標準 `cell_id` 指定）を実装**する。一方、MCP ツール面は Phase 2 でバッチ型（`sandbox_run_notebook`）に集中し、MCP へのセル粒度セッションツール展開（`sandbox_open_session` / `sandbox_close_session` 等）は Phase 2 後半〜Phase 3 の任意拡張とする。
   * CLI・将来 MCP のいずれでも、セッション型の実行実体は必ず隔離ヘッドレス環境とし、アイドル／絶対 TTL による自動破棄と同時セッション数上限を強制する（第 5.3 章）。
4. **セッションライフサイクルに応じたツール解放の考え方（注意点つき）**
   * Colab MCP の `notifications/tools/list_changed` による動的登録は「セッション未確立時に無効なセル操作ツールをエージェントへ見せない」設計意図として参考になる。
   * **取り込み時の制約（要注意）**: 動的登録は MCP クライアント側の `list_changed` 対応を要求するため、未対応クライアント（BlackClaw / HermesBot の MCP 実装状況は未確認）ではツールが使えなくなるリスクがある。したがって本製品では、**(a) 既定のバッチツール（`sandbox_run_notebook` 等）は常に静的公開** とし、**(b) 将来セル粒度セッションツールを MCP へ追加する場合も静的公開＋「未接続時は `sandbox_open_session` を呼ぶこと」を明示する機械可読エラー回復ガイダンスを基本** とし、`list_changed` はクライアント対応が確認できた場合の最適化オプションに留める。

### 9.4 借りられない部分（意図的に採用しない設計）

1. **利用者のブラウザタブへの常駐 WebSocket プロキシ（Session Proxy 方式）**
   * **理由**: 本製品は Discord 経由等の自律バッチ検証（窓なしヘッドレス実行）を要件としており、人間がデスクトップアプリを開いて待機することを前提にできない。また窓あり Tauri WebView への相乗りは `tauri-plugin-single-instance` の競合・人間の編集中ノートブックとの衝突・セッション隔離崩壊を招く（第 2.5 章・第 8 章）。
2. **クラウド実行・オンライン必須・外部 `pip` インストール許容**
   * **理由**: 完全ローカル・完全オフライン・STRICT ネットワーク遮断（`docs/architecture/security-network-policy.md`）は本製品の看板であり、いかなる形でも緩められない。パッケージは同梱オフライン wheel（`wheels/`・`jupyterlite/pypi/`）の範囲内に厳格限定し、不足パッケージはオンライン取得せず `sandbox_list_capabilities` で事前にエージェントへ通知する。
3. **文書化・上限の弱い出力形式と曖昧なエラー回復**
   * **理由**: Colab MCP の弱点として指摘されている出力スキーマ未整備・エラー回復ガイダンス不足をそのまま真似ると、エージェントの機械処理が破綻するだけでなく、本製品では `docs/archive/tauri-migration/RESULTS.md` で実証された **`stdout` 洪水（~290 KB〜2.9 MB）による実行パイプライン停滞** および LLM コンテキスト溢れに直結する。本設計ではこの弱点の裏返しとして、第 3 章のバージョン付き `RunResult` JSON スキーマ・3 層キャップ・構造化エラーコードに加え、**API ドキュメントとエージェント向けガイド（スキル的ドキュメント）を Phase 1 の合格条件級の正式成果物として必須化**する（第 6 章 Phase 1）。
4. **GPU 等の外部ランタイム切替（`change_runtime` 相当）**
   * **理由**: 単一のオフライン Pyodide WASM ランタイム上で動作するため対象外である（設定可能なのは `config.json` による同梱プリロードパッケージの選択と上限パラメータのみ）。

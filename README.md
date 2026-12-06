[English](README.en.md) | [日本語](README.md)

# JupyterSandbox (完全隔離型・AI連携デスクトップJupyter環境)

[![CI](https://github.com/chottokun/jupyter-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/chottokun/jupyter-sandbox/actions/workflows/ci.yml)
[![GitHub Release](https://img.shields.io/github/v/release/chottokun/jupyter-sandbox?color=blue&logo=github)](https://github.com/chottokun/jupyter-sandbox/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-informational)](#)
[![Python: Pyodide](https://img.shields.io/badge/Pyodide-314.0.5-3776AB?logo=python&logoColor=white)](docs/architecture/version-matrix.md)

WebAssembly (Pyodide) ベースの **JupyterLite** を **Tauri 2 (Rust + OS WebView)** でラップし、ローカル PC の環境を一切汚さない「完全隔離型・完全オフライン」の Python 実行環境を提供するデスクトップアプリケーションです。

さらに、コード実行エラー時やノートブック全体の振り返り時に **AI（ローカル LLM / Web AI チャット）へ渡す最適なプロンプトをワンクリックで生成・コピーできる機能** を JupyterLab 拡張機能として標準統合しています。

---

## 💻 動作環境

- **OS**: Windows 10 / 11 (64-bit)（主な配布対象）
- **ランタイム**: **Microsoft Edge WebView2 ランタイム**
  - Windows 11 には標準同梱されています。
  - Windows 10 等で未導入の場合は、[Microsoft 公式 WebView2 ダウンロードページ](https://developer.microsoft.com/en-us/microsoft-edge/webview2/) から Evergreen Bootstrapper / Standalone Installer を導入してください。

---

## 📦 使い方（配布版の導入・起動）

[GitHub Releases](https://github.com/chottokun/jupyter-sandbox/releases) から以下のいずれかをダウンロードして利用できます。

### 1. インストーラー版 (`JupyterSandbox-<version>-windows-setup.exe`)
- NSIS インストーラーを実行して導入します。
- ユーザーデータ（ノートブックや設定）は標準で `ドキュメント\JupyterSandbox\` に保存されます。

### 2. ポータブル版 (`JupyterSandbox-<version>-windows-portable.zip`)
- インストール不要です。ZIP を任意のフォルダに展開し、`jupyter-sandbox.exe` を起動するだけで利用できます。
- 実行ファイルと同階層の `portable.marker` により自動的にポータブルモードとして動作し、データは展開フォルダ直下の `.\data\` に自己完結保存されます。
- **注意**: 展開フォルダ内の `jupyterlite/` フォルダおよび `portable.marker` を移動・削除しないでください。
- アンインストールは展開したフォルダごと削除するだけです。

### ⚠️ Windows SmartScreen・ファイル整合性確認
未署名または新規署名の OSS バイナリでは、Windows SmartScreen による「Windows によって PC が保護されました」という警告画面が表示される場合があります。

1. **初回起動手順**: 「詳細情報」をクリックし、「実行」を選択してください。
2. **SHA-256 チェックサム確認 (PowerShell)**:
   ```powershell
   Get-FileHash .\JupyterSandbox-<version>-windows-setup.exe -Algorithm SHA256
   Get-FileHash .\JupyterSandbox-<version>-windows-portable.zip -Algorithm SHA256
   ```
   出力されたハッシュ値をリリース添付の `SHA256SUMS.txt` と比較してください。
3. **SLSA Provenance 検証 (GitHub CLI)**:
   ```bash
   gh attestation verify .\JupyterSandbox-<version>-windows-setup.exe --owner chottokun
   ```

---

## 📂 データ保存先・ログ・設定

### データ保存先と優先順位
保存先ディレクトリ内には `notebooks/`、`logs/`、`config.json`、`settings/` が配置されます。実行時のデータディレクトリは以下の優先順位（4 段階）で決定されます。

1. 環境変数 `EJS_DATA_DIR`
2. 設定ファイル（Windows: `%APPDATA%\JupyterSandbox\settings.json`）内の `dataDir`
3. ポータブルモード（実行ファイルと同階層の `portable.marker` または `.\data\` が存在する場合 → `<exe_dir>\data`）
4. 既定のユーザーフォルダ（`<Documents>\JupyterSandbox`）

**保存先の変更方法**: メニュー「設定 → データ保存先フォルダを変更...」から任意のフォルダを選択すると `settings.json` に永続化され、アプリ再起動後に反映されます。

### ログの場所
- `<data_dir>/logs/app.log` にタイムスタンプ付きで自動出力されます（5 MiB ごとにサイズローテーション、最大 3 世代 `app.log.1`〜`app.log.3` を保持）。
- メニュー「ヘルプ → ログファイルを開く (app.log)」または「ログフォルダを開く」から直接開けます。

---

## 🛡️ セキュリティ・STRICT 遮断ポリシー

Tauri 2 本番版は **完全隔離 (`STRICT`) 専用** として動作します（メニュー「外部ネットワーク接続: 完全隔離 (変更不可)」固定）。

1. **組み込み Rust HTTP サーバーの厳格 CSP**: `connect-src 'self' blob: data: http://127.0.0.1:<port> ws://127.0.0.1:*` により、ローカルアプリオリジン以外への `fetch` / `XHR` / WebSocket 通信を遮断します。
2. **Tauri WebView 制御**: `on_navigation`（ローカルサーバーオリジンと `about:blank` のみ許可）および `on_new_window`（新規ウィンドウ・外部遷移を全面 `Deny`）による多層防御を実施しています。
3. **OS ファイルシステム保護**: Python コードはブラウザ内の WebAssembly (Pyodide) サンドボックス上で実行され、ホスト側は許可されたデータディレクトリ配下の Contents API のみを公開します。

**実機での遮断確認**: ノートブック上で `await pyfetch("https://example.com")` を実行して通信が拒否されること、および外部リンクのクリックが遷移拒否されることで確認できます。詳細は [セキュリティ＆ネットワークポリシー設計書 (`docs/architecture/security-network-policy.md`)](docs/architecture/security-network-policy.md) を参照してください。

---

## 📓 同梱サンプルノートブック一覧

初回起動時にデータ保存先の `notebooks/` へ以下のノートブックが自動生成されます（既存ファイルは上書きされません）。すべてオフラインで実行でき、書き出したファイルはホストの `notebooks/` へ自動同期されます。

- `welcome.ipynb`: アプリの使い方・同梱ライブラリ概要・各サンプルへの案内
- `01_basic_python.ipynb`: 基本の計算と日本語表示
- `02_japanese_graph.ipynb`: `matplotlib` による日本語グラフ描画（自動フォント登録の実演）
- `03_pandas_and_csv.ipynb`: `pandas` による表データ作成・CSV 書き出し＆読み直し
- `04_file_read_write.ipynb`: ノートブックフォルダ内でのテキストファイル読み書き

---

## 🔄 旧 Electron 版・スパイク版からの移行案内

- **インストーラー版 / 通常起動**: 初回起動時、新しい保存先（`<Documents>\JupyterSandbox`）が空である場合に限り、旧保存先（`<Documents>\ejs-tauri-spike`、`%LOCALAPPDATA%\ejs-tauri-spike\data`、旧 Electron 版 `%APPDATA%\electron-jupyter-sandbox\data`）から `notebooks/` と `config.json`（および `settings/overrides.json`）を **非破壊・非上書きで自動コピー移行** します（元データは削除されません、`logs/` は除外）。
- **ポータブル版**: 旧 Electron ポータブル版フォルダ内の `.\data\` を、新しいポータブル ZIP 展開フォルダ直下へそのままコピーすることでデータを引き継げます。
- **旧 Electron v2.1.0 ソース参照**: 旧実装を参照する場合は Git タグ [`legacy/electron-v2.1.0`](https://github.com/chottokun/jupyter-sandbox/releases/tag/legacy/electron-v2.1.0) を確認してください。

---

## 🚀 開発者向けクイックスタート

### 1. 前提条件
- **Node.js**: `node@22.14.0`, `npm@10.9.2`（Volta 管理推奨）
- **Python & `uv`**: JupyterLite ビルドおよび検証用
- **Rust stable toolchain**: `cargo` / `rustc`
  - Linux で GUI ビルド・テストを行う場合は WebKitGTK 開発パッケージ（`libwebkit2gtk-4.1-dev` 等）が必要です。

### 2. 依存導入 & アセットビルド
```bash
npm install
uv sync
npm run build
```
> `npm run build` は JupyterLab 拡張機能 3 種 (`build:ext`) と Pyodide 同梱 JupyterLite 静的ツリー (`build:jupyter`) を生成します。

### 3. 開発起動
```bash
# デスクトップ GUI アプリとして起動 (tauri dev)
npm run dev

# ローカル HTTP サーバー単体起動 (EJS_SERVER_ONLY=1、Playwright E2E やブラウザ検証向け)
npm run dev:server
```

### 4. テスト & 品質検証
```bash
# Rust 単体テスト + JS テスト
npm test

# 全テスト一括 (Rust + JS + Wheel 整合性検証 + Pytest Wheel テスト)
npm run test:all

# オフライン同梱 Wheel のハッシュ & マニフェスト整合性検証のみ
npm run wheels:verify
```

**Playwright WebKit E2E 検証**（`EJS_SERVER_ONLY=1` の実サーバーに対して実行）:
```bash
cargo build --release --manifest-path src-tauri/Cargo.toml
# 起動したサーバーの EJS_SERVER_URL に対して実行:
uv run python tests/e2e/e2e_webkit.py <base_url> <data_dir>
uv run python tests/e2e/check_font_auto.py <base_url>
uv run python tests/e2e/check_network_block.py <base_url>
```

### 5. 配布用パッケージのビルド
事前アセットビルド (`npm run build`) 実行後、Tauri 2 パッケージを生成します（出力先: `src-tauri/target/release/bundle/`）。

```bash
# Windows NSIS インストーラー生成
npm run package:win

# Windows ポータブルステージ組立て (PowerShell)
pwsh -File scripts/package_windows_portable.ps1

# Linux (.deb / AppImage) ・ macOS (.dmg)
npm run package:linux
npm run package:mac
```

> [!TIP]
> **GitHub Actions による自動ビルド**
> `release.yml`（`release-please` によるリリースまたは `v*.*.*` タグ push、`workflow_dispatch`）により、Windows 上で NSIS インストーラー・ポータブル ZIP・`SHA256SUMS.txt`・SLSA Provenance が自動生成されます。

---

## 📁 ドキュメント一覧 (`docs/` - OKF v0.2 準拠)

本プロジェクトの技術ドキュメントは、**Open Knowledge Format (OKF) v0.2** に準拠して体系化されています：

- 📖 **[ナレッジベース目次 (`docs/README.md`)](docs/README.md)**
- 🏛️ **アーキテクチャ (`docs/architecture/`)**
  - [システムアーキテクチャ概要 (`docs/architecture/system-overview.md`)](docs/architecture/system-overview.md)
  - [セキュリティ＆ネットワークポリシー設計書 (`docs/architecture/security-network-policy.md`)](docs/architecture/security-network-policy.md)
  - [バージョン整合性マトリクス (`docs/architecture/version-matrix.md`)](docs/architecture/version-matrix.md)
- 🧩 **コンポーネント (`docs/components/`)**
  - [AI エラーコピー拡張機能 仕様 (`docs/components/ai-copy-extension.md`)](docs/components/ai-copy-extension.md)
  - [Pyodide Wasm カーネル & 配信基盤 (`docs/components/pyodide-kernel.md`)](docs/components/pyodide-kernel.md)
  - [Contents API & ホストドライブ連携 (`docs/components/contents-api-and-host-drive.md`)](docs/components/contents-api-and-host-drive.md)
- 📋 **手順書 / プレイブック (`docs/playbooks/`)**
  - [パッケージング手順書 (Tauri 2) (`docs/playbooks/packaging-guide.md`)](docs/playbooks/packaging-guide.md)
  - [メニュー & アイコン カスタマイズ手順書 (`docs/playbooks/menu-and-icon-guide.md`)](docs/playbooks/menu-and-icon-guide.md)
  - [OSS配布における信頼性確保 & リリースガイド (`docs/playbooks/release-trust-guide.md`)](docs/playbooks/release-trust-guide.md)
  - [完全オフライン Wheel 追加手順書 (`docs/playbooks/offline-wheels.md`)](docs/playbooks/offline-wheels.md)
  - [JupyterLab UI 日本語化手順書 (`docs/playbooks/localization.md`)](docs/playbooks/localization.md)
- 🛠️ **リファレンス (`docs/references/`)**
  - [トラブルシューティング & ナレッジベース (`docs/references/troubleshooting.md`)](docs/references/troubleshooting.md)
- 🤖 **エージェント連携レーン (`docs/agent-lane/`)**
  - [エージェント連携レーン API リファレンス (`docs/agent-lane/api.md`)](docs/agent-lane/api.md)
  - [エージェント連携レーン利用ガイド (`docs/agent-lane/agent-guide.md`)](docs/agent-lane/agent-guide.md)
  - [MCP クライアント利用ガイド (`docs/agent-lane/mcp-guide.md`)](docs/agent-lane/mcp-guide.md)

---

## 📄 ライセンス

本プロジェクトは [MIT License](LICENSE) のもとで公開されています。

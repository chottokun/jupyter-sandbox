[English](packaging-guide.en.md) | [日本語](packaging-guide.md)

---
type: Playbook
title: Tauri 2 パッケージング手順書
description: Tauri 2 (Rust + OS WebView) を用いた Windows (NSIS / ポータブル ZIP)・Linux・macOS 向け配布パッケージ生成手順。
tags:
  - packaging
  - tauri
  - nsis
  - portable
  - playbook
  - deployment
status: stable
generated:
  by: agent:antigravity
  at: '2026-12-05T07:00:00Z'
---

# Tauri 2 パッケージング手順書

本プレイブックでは、Tauri 2 構成の `JupyterSandbox` を配布用パッケージ（Windows NSIS インストーラー / ポータブル ZIP 等）としてビルドする手順を解説します。

## 1. 事前準備（アセットビルド）

Tauri ビルド（`src-tauri/tauri.conf.json`）はリポジトリルートの `jupyterlite/` をバンドルリソースとして参照するため、事前に静的アセットを生成します。

```bash
npm ci
uv sync
npm run build
```

> `npm run build` は `build:ext`（JupyterLab 拡張 4 種）と `build:jupyter`（Pyodide 同梱 JupyterLite + `overrides.json` 焼き込み）を実行します。

## 2. Windows 向けパッケージング

### A. NSIS インストーラー (`npm run package:win`)
Windows 環境上で実行します：
```bash
npm run package:win
```
- **内部コマンド**: `tauri build --bundles nsis`（`devDependencies` の `@tauri-apps/cli` を使用）
- **出力先**: `src-tauri/target/release/bundle/nsis/JupyterSandbox_<version>_x64-setup.exe`
- **データ保存先**: 既定で `<Documents>\JupyterSandbox\`

### B. ポータブル版ステージ組立て (`scripts/package_windows_portable.ps1`)
`npm run package:win`（または `cargo build --release --manifest-path src-tauri/Cargo.toml`）で生成したリリースバイナリを元に、自己完結ポータブル構成を組み立てます：
```powershell
pwsh -File scripts/package_windows_portable.ps1
Compress-Archive -Path "portable-stage/*" -DestinationPath "dist/JupyterSandbox-<version>-windows-portable.zip" -Force
```
- **生成される `portable-stage/` 構成**:
  ```text
  portable-stage/
  ├── jupyter-sandbox.exe
  ├── *.dll                        # 依存 DLL（存在する場合）
  ├── jupyterlite/                 # Tauri 出力済み JupyterLite 静的ツリー
  ├── portable.marker              # 自動ポータブルモード判定マーカー
  ├── README.txt                   # 利用案内（build/portable/README.txt）
  └── 01_同梱ライブラリと使い方.txt  # 同梱 Wheel リファレンス
  ```
- スクリプトは必須ファイル（`jupyter-sandbox.exe`, `jupyterlite/lab/index.html`, `jupyterlite/jupyter-lite.json`, `portable.marker`, `README.txt`, `01_同梱ライブラリと使い方.txt`）の存在を自動検証します。
- 起動時は `portable.marker` の存在により自動的にポータブルモードとなり、データは実行ファイルと同階層の `.\data\` に保存されます。

## 3. Linux / macOS 向けパッケージング

各ターゲット OS 上で実行します（Linux では `libwebkit2gtk-4.1-dev` 等のシステム依存が必要です）：
```bash
# Linux (.deb / .AppImage)
npm run package:linux

# macOS (.dmg)
npm run package:mac
```
- **出力先**: `src-tauri/target/release/bundle/` 配下

## 4. GitHub Actions による自動ビルド & リリース

### PR / `main` push 検証 (`.github/workflows/tauri-windows.yml`)
- `src-tauri/**`, `packages/**`, `wheels/**`, `build/**`, 設定ファイル等の変更時に `windows-latest` 上で自動実行されます。
- NSIS インストーラーと `portable-stage/` の両方をビルドしてワークフローアーティファクトへアップロードします。

### リリース公開 (`.github/workflows/release.yml`)
- `release-please` によるリリース作成、`v*.*.*` タグ push、または `workflow_dispatch` で起動します。
- `windows-latest` 上で以下を自動実行し、[GitHub Releases](https://github.com/chottokun/electron-jupyter-sandbox/releases) へ公開します：
  1. `npm run build` ＋ `npm run package:win` → `dist/JupyterSandbox-<version>-windows-setup.exe`
  2. `scripts/package_windows_portable.ps1` ＋ `Compress-Archive` → `dist/JupyterSandbox-<version>-windows-portable.zip`
  3. Microsoft Defender スキャン（`MpCmdRun.exe`）
  4. `SHA256SUMS.txt` 生成および SLSA Artifact Attestations 付与

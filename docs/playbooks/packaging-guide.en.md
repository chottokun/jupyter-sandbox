[English](packaging-guide.en.md) | [日本語](packaging-guide.md)

---
type: Playbook
title: Tauri 2 Packaging Guide
description: Procedures for building Windows (NSIS / Portable ZIP), Linux, and macOS distribution packages with Tauri 2.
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

# Tauri 2 Packaging Guide

This playbook explains how to package `JupyterSandbox` (Tauri 2) into distribution artifacts such as the Windows NSIS installer and Portable ZIP.

## 1. Prerequisite (Asset Build)

Because `src-tauri/tauri.conf.json` bundles `../jupyterlite` as a resource, build the static web assets first:

```bash
npm ci
uv sync
npm run build
```

> `npm run build` runs `build:ext` (the 4 JupyterLab extensions) and `build:jupyter` (Pyodide-bundled JupyterLite with `overrides.json` baked in).

## 2. Windows Packaging

### A. NSIS Installer (`npm run package:win`)
Run on a Windows host:
```bash
npm run package:win
```
- **Underlying command**: `tauri build --bundles nsis` (using `@tauri-apps/cli` from `devDependencies`)
- **Output**: `src-tauri/target/release/bundle/nsis/JupyterSandbox_<version>_x64-setup.exe`
- **Default Data Directory**: `<Documents>\JupyterSandbox\`

### B. Portable Stage Assembly (`scripts/package_windows_portable.ps1`)
Assemble a self-contained portable folder from the release build (`npm run package:win` or `cargo build --release --manifest-path src-tauri/Cargo.toml`):
```powershell
pwsh -File scripts/package_windows_portable.ps1
Compress-Archive -Path "portable-stage/*" -DestinationPath "dist/JupyterSandbox-<version>-windows-portable.zip" -Force
```
- **Assembled `portable-stage/` layout**:
  ```text
  portable-stage/
  ├── jupyter-sandbox.exe
  ├── *.dll                        # Runtime DLLs (if present)
  ├── jupyterlite/                 # Built JupyterLite static tree
  ├── portable.marker              # Enables automatic portable mode
  ├── README.txt                   # User guide (build/portable/README.txt)
  └── 01_同梱ライブラリと使い方.txt  # Bundled wheels reference
  ```
- The script asserts the presence of all required files (`jupyter-sandbox.exe`, `jupyterlite/lab/index.html`, `jupyterlite/jupyter-lite.json`, `portable.marker`, `README.txt`, `01_同梱ライブラリと使い方.txt`).
- At runtime, `portable.marker` activates portable mode so all data is stored under `.\data\` next to the executable.

## 3. Linux & macOS Packaging

Run on the target OS (Linux requires WebKitGTK development packages such as `libwebkit2gtk-4.1-dev`):
```bash
# Linux (.deb / .AppImage)
npm run package:linux

# macOS (.dmg)
npm run package:mac
```
- **Output**: under `src-tauri/target/release/bundle/`

## 4. Automated Builds & Releases via GitHub Actions

### PR / `main` Verification (`.github/workflows/tauri-windows.yml`)
- Triggered on `windows-latest` when `src-tauri/**`, `packages/**`, `wheels/**`, `build/**`, or build configuration files change.
- Builds both the NSIS installer and `portable-stage/` and uploads them as workflow artifacts.

### Release Publishing (`.github/workflows/release.yml`)
- Triggered by `release-please` releases, `v*.*.*` tag pushes, or `workflow_dispatch`.
- Automates the following pipeline on `windows-latest` and publishes to [GitHub Releases](https://github.com/chottokun/electron-jupyter-sandbox/releases):
  1. `npm run build` + `npm run package:win` → `dist/JupyterSandbox-<version>-windows-setup.exe`
  2. `scripts/package_windows_portable.ps1` + `Compress-Archive` → `dist/JupyterSandbox-<version>-windows-portable.zip`
  3. Microsoft Defender scan (`MpCmdRun.exe`)
  4. `SHA256SUMS.txt` generation and SLSA Artifact Attestations

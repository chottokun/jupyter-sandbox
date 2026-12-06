[English](README.en.md) | [日本語](README.md)

# JupyterSandbox (Fully Isolated & AI-Integrated Desktop Jupyter Environment)

[![CI](https://github.com/chottokun/jupyter-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/chottokun/jupyter-sandbox/actions/workflows/ci.yml)
[![GitHub Release](https://img.shields.io/github/v/release/chottokun/jupyter-sandbox?color=blue&logo=github)](https://github.com/chottokun/jupyter-sandbox/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-informational)](#)
[![Python: Pyodide](https://img.shields.io/badge/Pyodide-314.0.5-3776AB?logo=python&logoColor=white)](docs/architecture/version-matrix.en.md)

A desktop application that wraps **JupyterLite** (powered by WebAssembly / Pyodide) inside **Tauri 2 (Rust + OS WebView)**, providing a completely isolated and fully offline Python execution environment that leaves zero footprint on your local OS environment.

It comes standard with an integrated JupyterLab extension that **generates and copies optimal prompts for AI (Local LLMs / Web AI Chats) with a single click** for cell execution errors or full notebooks.

---

## 💻 System Requirements

- **OS**: Windows 10 / 11 (64-bit) (primary distribution target)
- **Runtime**: **Microsoft Edge WebView2 Runtime**
  - Pre-installed on Windows 11.
  - On Windows 10 or systems without WebView2, install it from the [official Microsoft WebView2 download page](https://developer.microsoft.com/en-us/microsoft-edge/webview2/).

---

## 📦 Usage (Installer & Portable Editions)

Download either package from [GitHub Releases](https://github.com/chottokun/jupyter-sandbox/releases):

### 1. Installer Edition (`JupyterSandbox-<version>-windows-setup.exe`)
- Run the NSIS installer to install the application.
- User data (notebooks and configuration) is saved by default to `Documents\JupyterSandbox\`.

### 2. Portable Edition (`JupyterSandbox-<version>-windows-portable.zip`)
- No installation required. Extract the ZIP to any folder and run `jupyter-sandbox.exe`.
- The `portable.marker` file next to the executable automatically enables portable mode, storing all data self-contained in `.\data\` inside the extracted folder.
- **Note**: Do not move or delete the `jupyterlite/` folder or `portable.marker` inside the extracted directory.
- To uninstall, simply delete the extracted folder.

### ⚠️ Windows SmartScreen & Integrity Verification
For unsigned or newly signed OSS binaries, Windows SmartScreen may display a "Windows protected your PC" warning screen.

1. **First Launch**: Click "More info" and select "Run anyway".
2. **SHA-256 Checksum Verification (PowerShell)**:
   ```powershell
   Get-FileHash .\JupyterSandbox-<version>-windows-setup.exe -Algorithm SHA256
   Get-FileHash .\JupyterSandbox-<version>-windows-portable.zip -Algorithm SHA256
   ```
   Compare the output hash against `SHA256SUMS.txt` attached to the release.
3. **SLSA Provenance Verification (GitHub CLI)**:
   ```bash
   gh attestation verify .\JupyterSandbox-<version>-windows-setup.exe --owner chottokun
   ```

---

## 📂 Data Directory, Logs & Settings

### Data Directory Resolution Priority
The data directory contains `notebooks/`, `logs/`, `config.json`, and `settings/`. At startup, the data directory is resolved in the following priority order (4 levels):

1. Environment variable `EJS_DATA_DIR`
2. `dataDir` in the settings file (Windows: `%APPDATA%\JupyterSandbox\settings.json`)
3. Portable mode (`portable.marker` or `.\data\` next to the executable → `<exe_dir>\data`)
4. Default user folder (`<Documents>\JupyterSandbox`)

**Changing the Data Directory**: Use the menu "Settings → Change Data Folder..." (`設定 → データ保存先フォルダを変更...`) to persist a custom path to `settings.json`, applied after restarting the app.

### Log Files
- Logs are automatically written with timestamps to `<data_dir>/logs/app.log` (size-rotated at 5 MiB, keeping up to 3 generations `app.log.1`–`app.log.3`).
- Accessible directly from the "Help → Open Log File (app.log) / Open Log Folder" menu.

---

## 🛡️ Security & STRICT Isolation Policy

The Tauri 2 production release operates exclusively in **Fully Isolated (`STRICT`) mode** (fixed in menu: "External Network: Fully Isolated (Locked)").

1. **Strict CSP in Embedded Rust HTTP Server**: `connect-src 'self' blob: data: http://127.0.0.1:<port> ws://127.0.0.1:*` blocks `fetch` / `XHR` / WebSocket requests to any origin outside the local app server.
2. **Tauri WebView Guards**: Defense-in-depth via `on_navigation` (allows only the local server origin and `about:blank`) and `on_new_window` (denies all new windows and external navigations).
3. **OS Filesystem Isolation**: Python code executes inside the WebAssembly (Pyodide) sandbox, and the host exposes only the Contents API scoped to the configured data directory.

**Verifying Isolation**: Run `await pyfetch("https://example.com")` in a notebook cell and confirm it fails, and verify external link clicks are blocked. See [Security & Network Policy Design (`docs/architecture/security-network-policy.en.md`)](docs/architecture/security-network-policy.en.md) for details.

---

## 📓 Bundled Sample Notebooks

On first launch, the following sample notebooks are automatically seeded into `notebooks/` (existing files are never overwritten). All run offline, and written files are automatically synced to the host `notebooks/` directory:

- `welcome.ipynb`: Quick overview of the app, bundled libraries, and sample notebooks
- `01_basic_python.ipynb`: Basic calculations and Japanese text output
- `02_japanese_graph.ipynb`: Japanese chart rendering with `matplotlib` (automatic font registration)
- `03_pandas_and_csv.ipynb`: DataFrames with `pandas`, CSV export and reload
- `04_file_read_write.ipynb`: Reading and writing text files inside the notebooks folder

---

## 🔄 Migrating from Legacy Electron / Spike Versions

- **Installer / Standard Edition**: On first launch when the new data directory (`<Documents>\JupyterSandbox`) is fresh, `notebooks/` and `config.json` (plus `settings/overrides.json`) are **automatically copied non-destructively without overwriting** from legacy locations (`<Documents>\ejs-tauri-spike`, `%LOCALAPPDATA%\ejs-tauri-spike\data`, and legacy Electron `%APPDATA%\electron-jupyter-sandbox\data`). Original data is preserved (`logs/` is excluded).
- **Portable Edition**: Copy `.\data\` from your legacy Electron portable folder directly into the new portable ZIP folder.
- **Legacy Electron Source Reference**: See Git tag [`legacy/electron-v2.1.0`](https://github.com/chottokun/jupyter-sandbox/releases/tag/legacy/electron-v2.1.0).

---

## 🚀 Developer Quick Start

### 1. Prerequisites
- **Node.js**: `node@22.14.0`, `npm@10.9.2` (Volta recommended)
- **Python & `uv`**: For JupyterLite builds and verification
- **Rust stable toolchain**: `cargo` / `rustc`
  - On Linux, WebKitGTK development packages (`libwebkit2gtk-4.1-dev`, etc.) are required for GUI builds and tests.

### 2. Install Dependencies & Build Assets
```bash
npm install
uv sync
npm run build
```
> `npm run build` builds the 3 JupyterLab extensions (`build:ext`) and the Pyodide-bundled JupyterLite static tree (`build:jupyter`).

### 3. Development Launch
```bash
# Launch desktop GUI app (tauri dev)
npm run dev

# Launch local HTTP server only (EJS_SERVER_ONLY=1, for Playwright E2E or browser debugging)
npm run dev:server
```

### 4. Testing & Quality Verification
```bash
# Rust unit tests + JS tests
npm test

# Full test suite (Rust + JS + wheel integrity verification + Pytest wheel tests)
npm run test:all

# Offline bundled wheels SHA256 integrity & manifest validation
npm run wheels:verify
```

**Playwright WebKit E2E Verification** (against the `EJS_SERVER_ONLY=1` server):
```bash
cargo build --release --manifest-path src-tauri/Cargo.toml
# Run against the EJS_SERVER_URL printed by the server:
uv run python tests/e2e/e2e_webkit.py <base_url> <data_dir>
uv run python tests/e2e/check_font_auto.py <base_url>
uv run python tests/e2e/check_network_block.py <base_url>
```

### 5. Building Distribution Packages
After running `npm run build`, generate Tauri 2 bundles (output under `src-tauri/target/release/bundle/`):

```bash
# Windows NSIS installer
npm run package:win

# Windows portable stage assembly (PowerShell)
pwsh -File scripts/package_windows_portable.ps1

# Linux (.deb / AppImage) and macOS (.dmg)
npm run package:linux
npm run package:mac
```

> [!TIP]
> **Automated Builds via GitHub Actions**
> `release.yml` (triggered by `release-please`, `v*.*.*` tag push, or `workflow_dispatch`) automatically builds the Windows NSIS installer, portable ZIP, `SHA256SUMS.txt`, and SLSA Provenance on Windows runners.

---

## 📁 Documentation Overview (`docs/` - OKF v0.2 Compliant)

The technical documentation is structured in compliance with **Open Knowledge Format (OKF) v0.2**:

- 📖 **[Knowledge Base Index (`docs/README.en.md`)](docs/README.en.md)**
- 🏛️ **Architecture (`docs/architecture/`)**
  - [System Architecture Overview (`docs/architecture/system-overview.en.md`)](docs/architecture/system-overview.en.md)
  - [Security & Network Policy Design (`docs/architecture/security-network-policy.en.md`)](docs/architecture/security-network-policy.en.md)
  - [Version Matrix (`docs/architecture/version-matrix.en.md`)](docs/architecture/version-matrix.en.md)
- 🧩 **Components (`docs/components/`)**
  - [AI Error Copy Extension Specification (`docs/components/ai-copy-extension.en.md`)](docs/components/ai-copy-extension.en.md)
  - [Pyodide Wasm Kernel & Delivery Platform (`docs/components/pyodide-kernel.en.md`)](docs/components/pyodide-kernel.en.md)
  - [Contents API & Host Drive (`docs/components/contents-api-and-host-drive.en.md`)](docs/components/contents-api-and-host-drive.en.md)
- 📋 **Playbooks (`docs/playbooks/`)**
  - [Packaging Guide (Tauri 2) (`docs/playbooks/packaging-guide.en.md`)](docs/playbooks/packaging-guide.en.md)
  - [Menu & Icon Customization Guide (`docs/playbooks/menu-and-icon-guide.md`)](docs/playbooks/menu-and-icon-guide.md)
  - [OSS Release & Trust Assurance Guide (`docs/playbooks/release-trust-guide.md`)](docs/playbooks/release-trust-guide.md)
  - [Fully Offline Wheels Guide (`docs/playbooks/offline-wheels.en.md`)](docs/playbooks/offline-wheels.en.md)
  - [JupyterLab UI Localization Guide (`docs/playbooks/localization.md`)](docs/playbooks/localization.md)
- 🛠️ **References (`docs/references/`)**
  - [Troubleshooting & Knowledge Base (`docs/references/troubleshooting.md`)](docs/references/troubleshooting.md)
- 🤖 **Agent Lane (`docs/agent-lane/`, in Japanese)**
  - [Agent Lane API Reference (`docs/agent-lane/api.md`)](docs/agent-lane/api.md)
  - [Agent Lane Guide (`docs/agent-lane/agent-guide.md`)](docs/agent-lane/agent-guide.md)
  - [MCP Client Guide (`docs/agent-lane/mcp-guide.md`)](docs/agent-lane/mcp-guide.md)

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

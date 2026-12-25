# Changelog

## [3.2.3](https://github.com/chottokun/jupyter-sandbox/compare/v3.2.2...v3.2.3) (2026-12-25)


### Dependencies & Build

* **deps:** bump domutils from 4.0.2 to 4.1.2 ([457ee13](https://github.com/chottokun/jupyter-sandbox/commit/457ee13def156e6fa54c0f4ca92b5f8c2aff724d))
* **deps:** bump domutils from 4.0.2 to 4.1.2 ([a21376d](https://github.com/chottokun/jupyter-sandbox/commit/a21376d86bbe2787c64370624b13d61e10ad37dc))
* **deps:** bump es-toolkit from 1.52.0 to 1.54.0 ([b14fadb](https://github.com/chottokun/jupyter-sandbox/commit/b14fadbb71cae2db752b0d116a09e26cad8d4225))
* **deps:** bump es-toolkit from 1.52.0 to 1.54.0 ([a87c5f4](https://github.com/chottokun/jupyter-sandbox/commit/a87c5f4c61ece1d0db2ef429c5cdd32020caa0fc))
* **deps:** bump postcss-selector-parser from 7.1.6 to 7.2.1 ([bb90bf9](https://github.com/chottokun/jupyter-sandbox/commit/bb90bf9abe7590e5f3dedb8c8ec784436879f12e))
* **deps:** bump postcss-selector-parser from 7.1.6 to 7.2.1 ([8149a47](https://github.com/chottokun/jupyter-sandbox/commit/8149a4743c6ec6eb098a8de7414417395be0150b))

## [3.2.2](https://github.com/chottokun/jupyter-sandbox/compare/v3.2.1...v3.2.2) (2026-12-07)


### Bug Fixes

* **tauri:** load optional settings/overrides.json safely and remove broken menu items ([4063442](https://github.com/chottokun/jupyter-sandbox/commit/4063442be4be6d2f26f0c73b8071eda560b7ef24))
* **ui:** improve AI cell copy, export feedback, zoom controls, and portable precedence ([b7f8b3d](https://github.com/chottokun/jupyter-sandbox/commit/b7f8b3d1b1eade8e8433a0221f6dd5f232dac3c7))

## [3.2.1](https://github.com/chottokun/jupyter-sandbox/compare/v3.2.0...v3.2.1) (2026-12-07)


### Dependencies & Build

* prune unwanted JupyterLite/Pyodide files and verify bundle ([0bdd929](https://github.com/chottokun/jupyter-sandbox/commit/0bdd9292a6001e39549cfff483706a6e20e184a7))


### Continuous Integration

* set 7-day retention for Windows build artifacts ([20fa7d0](https://github.com/chottokun/jupyter-sandbox/commit/20fa7d08714944c03fb1d2f32578563824cd9996))
* set 7-day retention for Windows build artifacts ([40fa480](https://github.com/chottokun/jupyter-sandbox/commit/40fa480d38e92f7453a6fb57dc0e6ba65c79ebf8))


### Documentation

* fix extension count (3 to 4) and align README install step to npm ci ([2fad265](https://github.com/chottokun/jupyter-sandbox/commit/2fad26528291737c5d2cf4c278bc8e7d13872729))
* fix extension count (3 to 4) and align README install step to npm ci ([c465fb7](https://github.com/chottokun/jupyter-sandbox/commit/c465fb7d981aafef4c0411638be1bc6222c31d49))
* fix stale session cell-timeout note in agent guide ([60f2f4d](https://github.com/chottokun/jupyter-sandbox/commit/60f2f4d91e10e3cdfbc4c2a64d9ed14b1341a355))
* fix stale session cell-timeout note in agent guide ([c27f261](https://github.com/chottokun/jupyter-sandbox/commit/c27f2619c0babe7c6e945a324eda087d8ac00e89))

## [3.2.0](https://github.com/chottokun/jupyter-sandbox/compare/v3.1.0...v3.2.0) (2026-12-06)


### Features

* **agent-runner:** add session cell timeout and kernel_hung handling ([ce14137](https://github.com/chottokun/jupyter-sandbox/commit/ce141376e58b8d0190094078742786ef21fa5f52))
* **agent-runner:** add session cell timeout and kernel_hung handling ([254ef13](https://github.com/chottokun/jupyter-sandbox/commit/254ef13b0194960f9751172f93d24bef1aa6b9db))
* **agent-runner:** per-cell timeout diagnostics + shared finalize logic ([5d10fe1](https://github.com/chottokun/jupyter-sandbox/commit/5d10fe1a95e18a15c348b3c2e320d34f709a0cba))
* **agent-runner:** preserve per-cell timeout diagnostics and share finalize logic ([0e6a67d](https://github.com/chottokun/jupyter-sandbox/commit/0e6a67db301041b601756e8e0e4f048db3b2a2e3))
* **agent-runner:** throttled auto-GC for jobs + session GC false-kill fix ([a189344](https://github.com/chottokun/jupyter-sandbox/commit/a189344515e40bd520005894890f34e86b21a314))
* **agent-runner:** throttled auto-GC for jobs and fix session GC false-kill ([4a2df32](https://github.com/chottokun/jupyter-sandbox/commit/4a2df3243a01bc1acfdf967a850a7eff8a306b48))
* gate agent bridge activation on the server side only ([1ba2255](https://github.com/chottokun/jupyter-sandbox/commit/1ba22552fe76cdfa3c22af3cc2fcb7d6aae88ece))
* gate agent bridge activation on the server side only ([7e61e6b](https://github.com/chottokun/jupyter-sandbox/commit/7e61e6bfe5ca5b9af2c2eaee5efe070d2ebb1773))

## [3.1.0](https://github.com/chottokun/jupyter-sandbox/compare/v3.0.0...v3.1.0) (2026-12-06)


### Features

* add agent bridge extension and preload completion signal (agent lane phase 1) ([a57fd6c](https://github.com/chottokun/jupyter-sandbox/commit/a57fd6c39fa941830ac2cda6c914b5937f22e408))
* add headless agent runner CLI with session support (agent lane phase 1) ([328a07b](https://github.com/chottokun/jupyter-sandbox/commit/328a07bb4fe9bf2352b132a17e39edc799debf23))
* add MCP stdio wrapper and job queue with workers concurrency control (agent lane phase 2) ([96fda7d](https://github.com/chottokun/jupyter-sandbox/commit/96fda7de9b2e5e5f4668e41c5ad3130dadeb5225))
* add per-cell kernel stdout/stderr caps and EJS_NO_SEED (agent lane phase 0) ([4c6dbbc](https://github.com/chottokun/jupyter-sandbox/commit/4c6dbbcc1c283c04cd49b8279227dd7849ddda7b))
* agent lane phase 0 - kernel stdout/stderr caps and seed suppression ([94f8a18](https://github.com/chottokun/jupyter-sandbox/commit/94f8a18194243faea8b5a63e9d692a75a7a230ae))
* agent lane phase 1 - headless runner CLI, agent bridge, and docs ([11bee6e](https://github.com/chottokun/jupyter-sandbox/commit/11bee6ebf01b5698ae199ba423df9d4b1da36a22))
* agent lane phase 2 — MCP stdio wrapper and job queue (workers concurrency control) ([ad80933](https://github.com/chottokun/jupyter-sandbox/commit/ad80933ca0c5defe176063f926f5b332ef866ff9))


### Bug Fixes

* **agent-runner,drive:** validate notebook JSON early and preserve binary DriveFS sync ([3cb0a59](https://github.com/chottokun/jupyter-sandbox/commit/3cb0a59abb31912ce73b3ad0f6099e82854f4b09))
* **agent-runner:** normalize staged kernelspec and retry bridge wait after reload ([6d53ea0](https://github.com/chottokun/jupyter-sandbox/commit/6d53ea0c96d15266a19ed4cc56f383318ac61de0))
* **agent-runner:** normalize staged kernelspec and retry bridge wait after reload ([4e4c32b](https://github.com/chottokun/jupyter-sandbox/commit/4e4c32b59e12308f6807bc5b14201c43379e0b67))
* **agent-runner:** validate notebook JSON early and preserve binary files in DriveFS sync ([d471156](https://github.com/chottokun/jupyter-sandbox/commit/d4711564e7f59bce635b996ff0f0a299cbe1eb99))


### Dependencies & Build

* **deps:** bump dompurify from 3.4.17 to 3.5.1 ([5217aae](https://github.com/chottokun/jupyter-sandbox/commit/5217aae2d04ed72c00352f3311d4329fbfa6b5a7))
* **deps:** bump filelock from 4.2.1 to 4.3.0 ([7b4f99e](https://github.com/chottokun/jupyter-sandbox/commit/7b4f99ec8823aad8e33ea0b48e1816b177fa5855))


### Documentation

* add agent lane API reference and agent guide ([383930c](https://github.com/chottokun/jupyter-sandbox/commit/383930c1d094e891089b43cdbafd0828053cce41))
* add agent lane architecture design ([f908235](https://github.com/chottokun/jupyter-sandbox/commit/f90823561a273a805af15ec3fd71f25dcbb3d526))
* add agent lane to README documentation index ([a4bb289](https://github.com/chottokun/jupyter-sandbox/commit/a4bb289a86feca8b194fe5e5e4c998a3c70a8514))
* add agent lane to README.en documentation index ([6f0e8ba](https://github.com/chottokun/jupyter-sandbox/commit/6f0e8ba5afe6ed90c8be3c6e240f22fc3c5d58af))
* **agent-lane:** add MCP client guide ([fca4b9f](https://github.com/chottokun/jupyter-sandbox/commit/fca4b9f8ad01a6f8d4a94c4f7d2aabaf524dc22d))
* **agent-lane:** fix documentation review findings ([d17e8b5](https://github.com/chottokun/jupyter-sandbox/commit/d17e8b5149dac76544d3e187b435a77c738e3219))
* **agent-lane:** fix documentation review findings ([73501fa](https://github.com/chottokun/jupyter-sandbox/commit/73501facd3f47a4ec18f216ca18ca98a31f3ffff))
* **agent-lane:** link MCP guide from agent guide ([566a383](https://github.com/chottokun/jupyter-sandbox/commit/566a3837a67e64eadeebe1db728c37f1f4c82ee1))
* **agent-lane:** link MCP guide from API reference ([acf8ae4](https://github.com/chottokun/jupyter-sandbox/commit/acf8ae4a4a8f5816acde0c77daef588f7fdc9a40))
* **agent-lane:** mark agy MCP client as verified end-to-end ([dcf538f](https://github.com/chottokun/jupyter-sandbox/commit/dcf538f5b837a35d7e9d086828b6910d65287eb4))
* **agent-lane:** MCP クライアント利用ガイドを追加 ([6b3554a](https://github.com/chottokun/jupyter-sandbox/commit/6b3554a86f1f68fb86124cdcc0ca1bb24f43555c))
* **agent-runner:** link MCP guide from README ([883fab6](https://github.com/chottokun/jupyter-sandbox/commit/883fab6a9c094100bb493a8df3c4dfc8b877885f))
* approve agent lane design; add CLI cell sessions, correction use case, docs deliverables ([89e8d2a](https://github.com/chottokun/jupyter-sandbox/commit/89e8d2acb160fe4f08616d75da755bffa64f8f1f))
* update repository links to jupyter-sandbox ([872a755](https://github.com/chottokun/jupyter-sandbox/commit/872a755e9e38462f5e09ff709cdf3b90ad7c710d))
* update repository links to jupyter-sandbox ([9a99baa](https://github.com/chottokun/jupyter-sandbox/commit/9a99baadf536cb5004614bd9c3f26b4245235438))
* update repository links to jupyter-sandbox ([aa8e4f9](https://github.com/chottokun/jupyter-sandbox/commit/aa8e4f9b6173401c6bd5a95c1248e7ee99e40c08))

## [3.0.0](https://github.com/chottokun/jupyter-sandbox/compare/v2.1.0...v3.0.0) (2026-12-05)


### Features

* adopt JupyterSandbox identity with legacy data compatibility ([cc70c7d](https://github.com/chottokun/jupyter-sandbox/commit/cc70c7d482de857e84182b2a11ca1fec9bcafc8c))
* **server,contents:** reload config dynamically and implement copy_from ([110cbf4](https://github.com/chottokun/jupyter-sandbox/commit/110cbf4d27b82a327be83fe5747f5b064277b002))


### Bug Fixes

* **deps:** clear remaining npm audit vulnerabilities ([d1e0313](https://github.com/chottokun/jupyter-sandbox/commit/d1e0313e127b18a8b489c1a452b8ef49575bb87b))
* **deps:** Dependabot が更新できない glob / katex / sanitize-html を overrides で解決 ([cfa458d](https://github.com/chottokun/jupyter-sandbox/commit/cfa458d1c1f4372d8fe133d4037d0c2c5b52ebf3))
* **deps:** resolve Dependabot security updates for glob, katex, sanitize-html ([3c0ddbf](https://github.com/chottokun/jupyter-sandbox/commit/3c0ddbf483158c9c3daf340975675d6c699da1ba))
* restore automatic Japanese font registration in preload extension ([8ced153](https://github.com/chottokun/jupyter-sandbox/commit/8ced153f4b14f264027a441cc38c3809559e9803))


### Code Refactoring

* relocate Tauri shell to repository root layout ([a7ffedc](https://github.com/chottokun/jupyter-sandbox/commit/a7ffedc62a4675d53c3f73c94e7e481178a458c4))


### Continuous Integration

* formalize Tauri build and release workflows ([445eea7](https://github.com/chottokun/jupyter-sandbox/commit/445eea7f13d3bfe5aaab2339dbbfd2dcccbdeb90))


### Documentation

* record production migration results, stress test, and future items ([3d5db97](https://github.com/chottokun/jupyter-sandbox/commit/3d5db971b247addaa5d66ecfd3a9a8ef29d6a415))
* update B-tier docs for Tauri 2, archive Electron review, and clean win-extras ([0e600a4](https://github.com/chottokun/jupyter-sandbox/commit/0e600a48369988fd2324d2680d91d9139d334fe9))
* update README and core architecture docs for Tauri 2 ([86578af](https://github.com/chottokun/jupyter-sandbox/commit/86578af8586d00f15cdfd81409f000558ca21e35))


### Miscellaneous Chores

* designate 3.0.0 as the next release ([5e778c2](https://github.com/chottokun/jupyter-sandbox/commit/5e778c2e74fd4af603d35e40ed8d3915d059d841))

## [2.1.0](https://github.com/chottokun/electron-jupyter-sandbox/compare/v2.0.1...v2.1.0) (2026-11-21)


### Features

* add bidirectional file sync, native import/export IPC, AI context copy, and UX presets ([7390214](https://github.com/chottokun/electron-jupyter-sandbox/commit/73902146639fb2d6e0e2e9c846b5b0f7266a3a75))


### Continuous Integration

* **release:** automate version bump and release PR creation with Release Please ([a58fae5](https://github.com/chottokun/electron-jupyter-sandbox/commit/a58fae532cfa7250e104705b7929f439334601b6))

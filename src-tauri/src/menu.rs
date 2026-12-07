use crate::bridge::{self, BridgeState};
use crate::config::DEFAULT_PRELOAD_PACKAGES;
use serde_json::{Map, Value};
use std::collections::HashSet;
use std::error::Error;
use std::ffi::OsString;
use std::fs;
use std::path::Path;
use std::process::Command;
use tauri::menu::{
    CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu, SubmenuBuilder,
};
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

const LOCAL_WHEEL_ITEMS: &[(&str, &str)] = &[
    ("japanize-noto-sans-jp", "japanize-noto-sans-jp (日本語フォント・設定)"),
    ("seaborn", "seaborn (統計データ可視化)"),
    ("openpyxl", "openpyxl (Excel 入出力)"),
    ("python-docx", "python-docx (Word 操作)"),
    ("python-pptx", "python-pptx (PowerPoint 操作)"),
    ("pypdf", "pypdf (PDF 操作)"),
    ("reportlab", "reportlab (PDF 帳票生成)"),
    ("tabulate", "tabulate (テキスト表フォーマット)"),
    ("xlsxwriter", "xlsxwriter (Excel 高速生成)"),
    ("markdown", "markdown (Markdown パース・変換)"),
    ("piexif", "piexif (画像 EXIF メタデータ操作)"),
];

const PYODIDE_ITEMS: &[(&str, &str)] = &[
    ("matplotlib", "matplotlib (グラフ描画)"),
    ("pandas", "pandas (データ分析)"),
    ("numpy", "numpy (数値計算)"),
    ("scipy", "scipy (科学技術計算)"),
    ("scikit-learn", "scikit-learn (機械学習)"),
    ("sympy", "sympy (代数計算・微積分)"),
];

const PRESET_STANDARD: &[&str] = &[
    "japanize-noto-sans-jp",
    "matplotlib",
    "pandas",
    "numpy",
    "openpyxl",
];

const PRESET_OFFICE: &[&str] = &[
    "japanize-noto-sans-jp",
    "openpyxl",
    "xlsxwriter",
    "python-docx",
    "python-pptx",
    "pypdf",
    "reportlab",
    "tabulate",
];

const PRESET_MINIMAL: &[&str] = &["japanize-noto-sans-jp", "matplotlib", "openpyxl"];

fn read_config_json(config_path: &Path) -> Value {
    if let Ok(raw) = fs::read_to_string(config_path) {
        if let Ok(val) = serde_json::from_str::<Value>(&raw) {
            if val.is_object() {
                return val;
            }
        }
    }
    Value::Object(Map::new())
}

fn write_config_json(config_path: &Path, val: &Value) -> std::io::Result<()> {
    if let Some(parent) = config_path.parent() {
        fs::create_dir_all(parent)?;
    }
    let formatted = serde_json::to_string_pretty(val)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    fs::write(config_path, formatted)
}

fn read_preload_packages(config_path: &Path) -> Vec<String> {
    let val = read_config_json(config_path);
    if let Some(arr) = val.get("preloadPackages").and_then(|v| v.as_array()) {
        return arr
            .iter()
            .filter_map(|v| v.as_str().map(ToString::to_string))
            .collect();
    }
    DEFAULT_PRELOAD_PACKAGES
        .iter()
        .map(|s| (*s).to_string())
        .collect()
}

fn update_config_preload_packages(config_path: &Path, packages: &[String]) -> std::io::Result<()> {
    let mut val = read_config_json(config_path);
    let arr = packages.iter().map(|s| Value::String(s.clone())).collect();
    if let Some(obj) = val.as_object_mut() {
        obj.insert("preloadPackages".to_string(), Value::Array(arr));
    }
    write_config_json(config_path, &val)
}

pub fn build_menu(app: &AppHandle, state: &BridgeState) -> Result<Menu<Wry>, Box<dyn Error>> {
    let enabled_pkgs: HashSet<String> = read_preload_packages(&state.config_path)
        .into_iter()
        .collect();

    // ファイル
    let file_menu = SubmenuBuilder::new(app, "ファイル")
        .item(&MenuItem::with_id(
            app,
            "open-notebooks-folder",
            "📁 ノートブックフォルダを開く (エクスプローラー)",
            true,
            None::<&str>,
        )?)
        .separator()
        .item(&MenuItem::with_id(
            app,
            "import",
            "ノートブックをインポート (.ipynb)...",
            true,
            Some("CmdOrCtrl+O"),
        )?)
        .item(&MenuItem::with_id(
            app,
            "export",
            "ノートブックをエクスポート...",
            true,
            Some("CmdOrCtrl+Shift+S"),
        )?)
        .separator()
        .item(&PredefinedMenuItem::quit(app, Some("終了"))?)
        .build()?;

    // 編集
    let edit_menu = SubmenuBuilder::new(app, "編集")
        .item(&PredefinedMenuItem::undo(app, Some("元に戻す"))?)
        .item(&PredefinedMenuItem::redo(app, Some("やり直す"))?)
        .separator()
        .item(&PredefinedMenuItem::cut(app, Some("切り取り"))?)
        .item(&PredefinedMenuItem::copy(app, Some("コピー"))?)
        .item(&PredefinedMenuItem::paste(app, Some("貼り付け"))?)
        .item(&PredefinedMenuItem::select_all(app, Some("すべて選択"))?)
        .build()?;

    // 表示
    let view_menu = SubmenuBuilder::new(app, "表示")
        .item(&MenuItem::with_id(
            app,
            "reload",
            "再読み込み",
            true,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "toggle-fullscreen",
            "フルスクリーン切り替え",
            true,
            None::<&str>,
        )?)
        .separator()
        .item(&MenuItem::with_id(
            app,
            "zoom-reset",
            "実際のサイズ",
            true,
            Some("CmdOrCtrl+0"),
        )?)
        .item(&MenuItem::with_id(
            app,
            "zoom-in",
            "拡大",
            true,
            Some("CmdOrCtrl+="),
        )?)
        .item(&MenuItem::with_id(
            app,
            "zoom-out",
            "縮小",
            true,
            Some("CmdOrCtrl+-"),
        )?)
        .build()?;

    // ライブラリ -> プリセット一括設定
    let presets_submenu = SubmenuBuilder::with_id(app, "presets", "⚡ プリセット一括設定")
        .item(&MenuItem::with_id(
            app,
            "preset:standard",
            "📊 データ分析・オフィス標準セット (推奨)",
            true,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "preset:office",
            "🏢 オフィス文書処理フルセット (Excel / Word / PPT / PDF)",
            true,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "preset:minimal",
            "🪶 最小構成 (高速起動: 日本語フォント + Matplotlib + OpenPyXL)",
            true,
            None::<&str>,
        )?)
        .build()?;

    let mut lib_builder = SubmenuBuilder::new(app, "ライブラリ")
        .item(&MenuItem::with_id(
            app,
            "reload-settings",
            "🔄 現在のライブラリ設定を反映して再読み込み",
            true,
            None::<&str>,
        )?)
        .item(&presets_submenu)
        .separator()
        .item(&MenuItem::with_id(
            app,
            "header-local-wheels",
            "--- ローカル追加パッケージ (wheels) ---",
            false,
            None::<&str>,
        )?);

    for (pkg, label) in LOCAL_WHEEL_ITEMS {
        let checked = enabled_pkgs.contains(*pkg);
        let item = CheckMenuItem::with_id(
            app,
            format!("pkg:{pkg}"),
            *label,
            true,
            checked,
            None::<&str>,
        )?;
        lib_builder = lib_builder.item(&item);
    }

    lib_builder = lib_builder
        .separator()
        .item(&MenuItem::with_id(
            app,
            "header-pyodide",
            "--- Pyodide標準分析パッケージ ---",
            false,
            None::<&str>,
        )?);

    for (pkg, label) in PYODIDE_ITEMS {
        let checked = enabled_pkgs.contains(*pkg);
        let item = CheckMenuItem::with_id(
            app,
            format!("pkg:{pkg}"),
            *label,
            true,
            checked,
            None::<&str>,
        )?;
        lib_builder = lib_builder.item(&item);
    }

    let library_menu = lib_builder.build()?;

    // 設定
    let (change_dir_label, change_dir_enabled) = if state.is_portable {
        ("データ保存先: ポータブルモード (アプリ内 data/)", false)
    } else {
        ("データ保存先フォルダを変更...", true)
    };
    let settings_menu = SubmenuBuilder::new(app, "設定")
        .item(&MenuItem::with_id(
            app,
            "settings-open-notebooks",
            "📁 ノートブックフォルダを開く (エクスプローラー)",
            true,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "change-data-dir",
            change_dir_label,
            change_dir_enabled,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "open-data-dir",
            "データ保存先フォルダを開く (エクスプローラー)",
            true,
            None::<&str>,
        )?)
        .separator()
        .item(&MenuItem::with_id(
            app,
            "network-policy-locked",
            "外部ネットワーク接続: 完全隔離 (変更不可)",
            false,
            None::<&str>,
        )?)
        .build()?;

    // ヘルプ
    let help_menu = SubmenuBuilder::new(app, "ヘルプ")
        .item(&MenuItem::with_id(
            app,
            "open-log-file",
            "ログファイルを開く (app.log)",
            true,
            None::<&str>,
        )?)
        .item(&MenuItem::with_id(
            app,
            "open-log-dir",
            "ログフォルダを開く",
            true,
            None::<&str>,
        )?)
        .separator()
        .item(&MenuItem::with_id(
            app,
            "about",
            "バージョン・環境情報",
            true,
            None::<&str>,
        )?)
        .build()?;

    let items: [&Submenu<Wry>; 6] = [
        &file_menu,
        &edit_menu,
        &view_menu,
        &library_menu,
        &settings_menu,
        &help_menu,
    ];
    let menu_builder = Menu::new(app)?;
    for sub in items {
        menu_builder.append(sub)?;
    }

    Ok(menu_builder)
}

fn show_error(app: &AppHandle, message: &str) {
    app.dialog()
        .message(message)
        .title("エラー")
        .kind(MessageDialogKind::Error)
        .show(|_| {});
}

fn open_command_for_os(target_os: &str, path: &Path) -> (&'static str, Vec<OsString>) {
    match target_os {
        "windows" => {
            let normalized = path.to_string_lossy().replace('/', "\\");
            ("explorer", vec![OsString::from(normalized)])
        }
        "macos" => ("open", vec![path.as_os_str().to_os_string()]),
        _ => ("xdg-open", vec![path.as_os_str().to_os_string()]),
    }
}

fn spawn_open(path: &Path) -> std::io::Result<()> {
    let (program, args) = open_command_for_os(std::env::consts::OS, path);
    // Spawn only — never wait/check exit code (Windows explorer.exe returns 1 on success).
    let _child = Command::new(program).args(args).spawn()?;
    Ok(())
}

fn open_directory(app: &AppHandle, path: &Path) {
    if let Err(e) = fs::create_dir_all(path) {
        crate::log_error!("failed to create directory '{}': {e}", path.display());
        show_error(app, &format!("ディレクトリを作成できませんでした: {e}"));
        return;
    }
    if let Err(e) = spawn_open(path) {
        crate::log_error!("failed to open directory '{}': {e}", path.display());
        show_error(app, &format!("パスを開けませんでした: {e}"));
    }
}

fn open_file(app: &AppHandle, path: &Path, missing_message: &str) {
    if path.exists() {
        if let Err(e) = spawn_open(path) {
            crate::log_error!("failed to open file '{}': {e}", path.display());
            show_error(app, &format!("パスを開けませんでした: {e}"));
        }
    } else {
        show_error(app, missing_message);
    }
}

const MIN_ZOOM: f64 = 0.5;
const MAX_ZOOM: f64 = 2.0;
const ZOOM_STEP: f64 = 0.1;

/// 現在の倍率とアクション ID から次の WebView ズーム倍率を計算する
fn compute_next_zoom(current: f64, action: &str) -> f64 {
    let raw = match action {
        "zoom-reset" => 1.0,
        "zoom-in" => current + ZOOM_STEP,
        "zoom-out" => current - ZOOM_STEP,
        _ => current,
    };
    ((raw * 10.0).round() / 10.0).clamp(MIN_ZOOM, MAX_ZOOM)
}

fn reload_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.reload();
    }
}

fn rebuild_menu_and_prompt_reload(app: &AppHandle, state: &BridgeState, message: String) {
    match build_menu(app, state) {
        Ok(menu) => {
            if let Err(e) = app.set_menu(menu) {
                crate::log_error!("failed to set updated menu: {e}");
            }
        }
        Err(e) => {
            crate::log_error!("failed to rebuild menu: {e}");
        }
    }

    let app_handle = app.clone();
    app.dialog()
        .message(message)
        .title("カーネル設定の更新")
        .kind(MessageDialogKind::Info)
        .buttons(MessageDialogButtons::OkCancelCustom(
            "今すぐ再読み込み".to_string(),
            "あとで".to_string(),
        ))
        .show(move |ok| {
            if ok {
                reload_main_window(&app_handle);
            }
        });
}

pub fn handle_menu_event(app: &AppHandle, id: &str) {
    let state = app.state::<BridgeState>();

    match id {
        "open-notebooks-folder" | "settings-open-notebooks" => {
            open_directory(app, &state.notebooks_dir);
        }
        "open-data-dir" => {
            open_directory(app, &state.data_dir);
        }
        "open-log-file" => {
            let path = state.data_dir.join("logs").join("app.log");
            open_file(
                app,
                &path,
                "ログファイルがまだ作成されていないか、存在しません。",
            );
        }
        "open-log-dir" => {
            let path = state.data_dir.join("logs");
            open_directory(app, &path);
        }
        "import" => {
            bridge::do_import(app, &state);
        }
        "export" => {
            bridge::do_export(app, &state);
        }
        "reload" | "reload-settings" => {
            reload_main_window(app);
        }
        "toggle-fullscreen" => {
            if let Some(win) = app.get_webview_window("main") {
                let current = win.is_fullscreen().unwrap_or(false);
                let _ = win.set_fullscreen(!current);
            }
        }
        "zoom-reset" | "zoom-in" | "zoom-out" => {
            let next_zoom = {
                let mut guard = state
                    .zoom_level
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                let next = compute_next_zoom(*guard, id);
                *guard = next;
                next
            };
            if let Some(win) = app.get_webview_window("main") {
                if let Err(e) = win.set_zoom(next_zoom) {
                    crate::log_error!("WebView のズーム変更に失敗しました ({next_zoom}): {e}");
                }
            }
        }
        "change-data-dir" => {
            if state.is_portable {
                return;
            }
            let app_handle = app.clone();
            app.dialog()
                .file()
                .set_title("新しいデータ保存先フォルダを選択")
                .pick_folder(move |picked| {
                    let Some(fp) = picked else {
                        return;
                    };
                    let Ok(path) = fp.into_path() else {
                        return;
                    };
                    if let Err(e) = crate::config::save_bootstrap_data_dir(&path) {
                        show_error(&app_handle, &format!("設定の保存に失敗しました: {e}"));
                        return;
                    }

                    let env_override_note =
                        if std::env::var_os("EJS_DATA_DIR").is_some_and(|v| !v.is_empty()) {
                            "\n\n※ 現在、環境変数 EJS_DATA_DIR が設定されているため、環境変数が削除されるまでそちらが優先されます。"
                        } else {
                            ""
                        };

                    let app_for_restart = app_handle.clone();
                    app_handle
                        .dialog()
                        .message(format!(
                            "データ保存先フォルダを変更しました:\n{}\n\n変更を反映するにはアプリケーションの再起動が必要です。{env_override_note}",
                            path.display()
                        ))
                        .title("データ保存先の変更")
                        .kind(MessageDialogKind::Info)
                        .buttons(MessageDialogButtons::OkCancelCustom(
                            "今すぐ再起動".to_string(),
                            "あとで手動で再起動".to_string(),
                        ))
                        .show(move |ok| {
                            if ok {
                                app_for_restart.restart();
                            }
                        });
                });
        }
        "about" => {
            let ver = app.package_info().version.to_string();
            let data_dir = state.data_dir.display();
            let log_path = state.data_dir.join("logs").join("app.log");
            app.dialog()
                .message(format!(
                    "JupyterSandbox v{ver}\n\n現在のデータ保存先:\n{data_dir}\n\nログ保存先:\n{}\n\n・完全隔離型 WebAssembly (Pyodide) 実行環境\n・ローカルフォルダ直結 & 自動双方向ファイル同期\n・オフライン保証 (外部通信遮断 / ポリシー制御)",
                    log_path.display()
                ))
                .title("JupyterSandbox")
                .kind(MessageDialogKind::Info)
                .show(|_| {});
        }
        _ if id.starts_with("pkg:") => {
            let pkg_name = &id["pkg:".len()..];
            let mut packages = read_preload_packages(&state.config_path);
            if let Some(pos) = packages.iter().position(|p| p == pkg_name) {
                packages.remove(pos);
            } else {
                packages.push(pkg_name.to_string());
            }

            if let Err(e) = update_config_preload_packages(&state.config_path, &packages) {
                show_error(app, &format!("設定の保存に失敗しました: {e}"));
                return;
            }

            rebuild_menu_and_prompt_reload(
                app,
                &state,
                format!(
                    "ライブラリ [{pkg_name}] のプリロード設定を変更しました。\nカーネル起動時のライブラリ設定を更新するには、ページを再読み込みしてください。今すぐ再読み込みしますか？"
                ),
            );
        }
        _ if id.starts_with("preset:") => {
            let preset_name = &id["preset:".len()..];
            let preset_list: &[&str] = match preset_name {
                "standard" => PRESET_STANDARD,
                "office" => PRESET_OFFICE,
                "minimal" => PRESET_MINIMAL,
                _ => return,
            };
            let packages: Vec<String> = preset_list.iter().map(|s| (*s).to_string()).collect();

            if let Err(e) = update_config_preload_packages(&state.config_path, &packages) {
                show_error(app, &format!("設定の保存に失敗しました: {e}"));
                return;
            }

            rebuild_menu_and_prompt_reload(
                app,
                &state,
                "プリセットを適用しました。\nカーネル起動時のライブラリ設定を更新するには、ページを再読み込みしてください。今すぐ再読み込みしますか？".to_string(),
            );
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn open_command_for_windows_normalizes_slashes() {
        let (prog, args) = open_command_for_os("windows", Path::new("C:/Users/u/notebooks"));
        assert_eq!(prog, "explorer");
        assert_eq!(args, vec![OsString::from(r"C:\Users\u\notebooks")]);

        let (prog2, args2) = open_command_for_os("windows", Path::new(r"C:\Users\u\notebooks"));
        assert_eq!(prog2, "explorer");
        assert_eq!(args2, vec![OsString::from(r"C:\Users\u\notebooks")]);
    }

    #[test]
    fn open_command_for_linux_and_macos() {
        let (prog_linux, args_linux) = open_command_for_os("linux", Path::new("/tmp/nb"));
        assert_eq!(prog_linux, "xdg-open");
        assert_eq!(args_linux, vec![OsString::from("/tmp/nb")]);

        let (prog_macos, args_macos) = open_command_for_os("macos", Path::new("/tmp/nb"));
        assert_eq!(prog_macos, "open");
        assert_eq!(args_macos, vec![OsString::from("/tmp/nb")]);
    }

    #[test]
    fn compute_next_zoom_steps_and_clamps() {
        assert_eq!(compute_next_zoom(1.0, "zoom-in"), 1.1);
        assert_eq!(compute_next_zoom(1.0, "zoom-out"), 0.9);
        assert_eq!(compute_next_zoom(1.6, "zoom-reset"), 1.0);
        assert_eq!(compute_next_zoom(2.0, "zoom-in"), 2.0);
        assert_eq!(compute_next_zoom(0.5, "zoom-out"), 0.5);
    }
}

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod bridge;
mod config;
mod contents;
mod log;
mod menu;
mod server;

use std::collections::HashSet;
use std::sync::Mutex;
use tauri::Manager;

fn main() {
    let paths = config::RuntimePaths::resolve().expect("failed to resolve paths");
    log::init(&paths.data_dir);
    log_stderr_info!(
        "resolved data_dir: {} (source: {})",
        paths.data_dir.display(),
        paths.data_dir_source.as_str()
    );
    for warn in &paths.startup_warnings {
        log_error!("startup config warning: {warn}");
    }
    if let Some(ref report) = paths.migration_report {
        log_stderr_info!(
            "migrated legacy data from '{}' to '{}': copied={}, skipped_existing={}, errors={}",
            report.source_dir.display(),
            report.target_dir.display(),
            report.copied_files,
            report.skipped_existing,
            report.errors.len()
        );
        for err in &report.errors {
            log_error!("migration error: {err}");
        }
    }
    log_stderr_info!("resolved jupyterlite_dir: {}", paths.jupyterlite_dir.display());

    if std::env::var("EJS_SERVER_ONLY").as_deref() == Ok("1") {
        let (port, handle) = server::start(paths).expect("failed to start HTTP server");
        log_info!("EJS_SERVER_URL=http://127.0.0.1:{port}");
        handle.join().expect("server thread panicked");
        return;
    }

    let bridge_state = bridge::BridgeState {
        notebooks_dir: paths.notebooks_dir.clone(),
        data_dir: paths.data_dir.clone(),
        config_path: paths.data_dir.join("config.json"),
        is_portable: paths.data_dir_source == config::DataDirSource::Portable,
        zoom_level: Mutex::new(1.0),
        pending_export_targets: Mutex::new(HashSet::new()),
    };

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.unminimize();
                let _ = win.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .manage(bridge_state)
        .on_menu_event(|app, event| menu::handle_menu_event(app, event.id().as_ref()))
        .invoke_handler(tauri::generate_handler![
            bridge::ejs_open_file,
            bridge::ejs_save_file,
            bridge::ejs_complete_export_file,
            bridge::ejs_cancel_export_file,
        ])
        .setup(move |app| {
            let (port, _handle) = server::start(paths)
                .map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e))?;
            let url = format!("http://127.0.0.1:{port}/lab/index.html");
            log_info!("EJS_SERVER_URL=http://127.0.0.1:{port}");

            let parsed = tauri::Url::parse(&url)?;
            tauri::WebviewWindowBuilder::new(app, "main", tauri::WebviewUrl::External(parsed))
                .title("JupyterSandbox")
                .inner_size(1280.0, 800.0)
                .initialization_script(include_str!("shim.js"))
                .on_navigation(move |nav_url| {
                    if nav_url.as_str() == "about:blank" {
                        return true;
                    }
                    nav_url.scheme() == "http"
                        && nav_url.host_str() == Some("127.0.0.1")
                        && nav_url.port_or_known_default() == Some(port)
                })
                .on_new_window(|_url, _features| tauri::webview::NewWindowResponse::Deny)
                .build()?;

            let state = app.state::<bridge::BridgeState>();
            let app_menu = menu::build_menu(app.handle(), &state)?;
            app.set_menu(app_menu)?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

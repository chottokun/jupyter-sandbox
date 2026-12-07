use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde::Serialize;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_dialog::{DialogExt, FilePath};

pub struct BridgeState {
    pub notebooks_dir: PathBuf,
    pub data_dir: PathBuf,
    pub config_path: PathBuf,
    pub is_portable: bool,
    pub zoom_level: Mutex<f64>,
    pub pending_export_targets: Mutex<HashSet<PathBuf>>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OpenFileResult {
    pub filename: String,
    pub path: String,
    pub content: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveFileResult {
    pub success: bool,
    pub file_path: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ExportResult {
    pub success: bool,
    pub file_path: Option<String>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct FileImportedPayload {
    file_names: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    open_file: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct RequestExportDataPayload {
    target_path: String,
}

fn file_path_to_path_buf(fp: FilePath) -> Option<PathBuf> {
    fp.into_path().ok()
}

fn same_path(a: &Path, b: &Path) -> bool {
    match (fs::canonicalize(a), fs::canonicalize(b)) {
        (Ok(ca), Ok(cb)) => ca == cb,
        _ => a == b,
    }
}

#[tauri::command]
pub async fn ejs_open_file(app: AppHandle) -> Option<OpenFileResult> {
    let (tx, mut rx) = tauri::async_runtime::channel::<Option<FilePath>>(1);
    app.dialog()
        .file()
        .add_filter(
            "Jupyter Notebook / Files",
            &["ipynb", "py", "csv", "txt", "json"],
        )
        .add_filter("All Files", &["*"])
        .pick_file(move |picked| {
            let _ = tx.try_send(picked);
        });

    let picked = rx.recv().await.flatten()?;
    let path = file_path_to_path_buf(picked)?;

    tauri::async_runtime::spawn_blocking(move || {
        let bytes = fs::read(&path).ok()?;
        let content = String::from_utf8_lossy(&bytes).into_owned();
        let filename = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        Some(OpenFileResult {
            filename,
            path: path.to_string_lossy().into_owned(),
            content,
        })
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
pub async fn ejs_save_file(
    app: AppHandle,
    default_name: Option<String>,
    data: String,
) -> SaveFileResult {
    let file_name = default_name
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "notebook.ipynb".to_string());

    let (tx, mut rx) = tauri::async_runtime::channel::<Option<FilePath>>(1);
    app.dialog()
        .file()
        .set_file_name(&file_name)
        .add_filter("Jupyter Notebook", &["ipynb"])
        .add_filter("Python Script", &["py"])
        .add_filter("All Files", &["*"])
        .save_file(move |picked| {
            let _ = tx.try_send(picked);
        });

    let Some(picked) = rx.recv().await.flatten() else {
        return SaveFileResult {
            success: false,
            file_path: None,
        };
    };

    let Some(path) = file_path_to_path_buf(picked) else {
        return SaveFileResult {
            success: false,
            file_path: None,
        };
    };

    let path_str = path.to_string_lossy().into_owned();
    let write_res = tauri::async_runtime::spawn_blocking(move || fs::write(&path, data.as_bytes()))
        .await;

    match write_res {
        Ok(Ok(())) => SaveFileResult {
            success: true,
            file_path: Some(path_str),
        },
        _ => SaveFileResult {
            success: false,
            file_path: None,
        },
    }
}

#[tauri::command]
pub fn ejs_complete_export_file(
    state: State<BridgeState>,
    target_path: String,
    content: Option<String>,
    format: Option<String>,
) -> ExportResult {
    let path = PathBuf::from(&target_path);
    if !path.is_absolute() {
        return ExportResult {
            success: false,
            file_path: None,
            error: Some("target_path must be absolute".to_string()),
        };
    }

    let authorized = {
        let mut pending = match state.pending_export_targets.lock() {
            Ok(guard) => guard,
            Err(_) => {
                return ExportResult {
                    success: false,
                    file_path: None,
                    error: Some("pending_export_targets lock poisoned".to_string()),
                };
            }
        };
        pending.remove(&path)
    };

    if !authorized {
        return ExportResult {
            success: false,
            file_path: None,
            error: Some("target_path is not an authorized export target".to_string()),
        };
    }

    let payload = content.unwrap_or_default();
    let bytes: Vec<u8> = if format.as_deref() == Some("base64") {
        match STANDARD.decode(&payload) {
            Ok(decoded) => decoded,
            Err(e) => {
                return ExportResult {
                    success: false,
                    file_path: None,
                    error: Some(format!("invalid base64 payload: {e}")),
                };
            }
        }
    } else {
        payload.into_bytes()
    };

    match fs::write(&path, &bytes) {
        Ok(()) => ExportResult {
            success: true,
            file_path: Some(target_path),
            error: None,
        },
        Err(e) => ExportResult {
            success: false,
            file_path: None,
            error: Some(e.to_string()),
        },
    }
}

/// フロントエンド側でエクスポート対象取得等に失敗した場合に未消費の許可パスを破棄する
#[tauri::command]
pub fn ejs_cancel_export_file(state: State<BridgeState>, target_path: String) {
    let path = PathBuf::from(&target_path);
    if let Ok(mut pending) = state.pending_export_targets.lock() {
        pending.remove(&path);
    }
}

pub fn do_import(app: &AppHandle, state: &BridgeState) {
    let app_handle = app.clone();
    let notebooks_dir = state.notebooks_dir.clone();

    app.dialog()
        .file()
        .set_title("インポートするノートブック / ファイルを選択")
        .add_filter(
            "Jupyter Notebook / Python / Data",
            &[
                "ipynb", "py", "csv", "xlsx", "xls", "docx", "pptx", "pdf", "json", "txt", "md",
            ],
        )
        .add_filter("すべてのファイル", &["*"])
        .pick_files(move |picked_files| {
            let Some(files) = picked_files else {
                return;
            };
            if files.is_empty() {
                return;
            }

            tauri::async_runtime::spawn_blocking(move || {
                if let Err(e) = fs::create_dir_all(&notebooks_dir) {
                    crate::log_error!("failed to create notebooks_dir: {e}");
                    return;
                }

                let mut imported_names = Vec::new();
                let mut first_notebook: Option<String> = None;

                for fp in files {
                    let Some(src_path) = file_path_to_path_buf(fp) else {
                        continue;
                    };

                    let ext_no_dot = src_path
                        .extension()
                        .and_then(|e| e.to_str())
                        .unwrap_or("");
                    let ext_with_dot = if ext_no_dot.is_empty() {
                        String::new()
                    } else {
                        format!(".{ext_no_dot}")
                    };
                    let base = src_path
                        .file_stem()
                        .map(|s| s.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "imported".to_string());

                    let mut dest_name = format!("{base}{ext_with_dot}");
                    let mut dest_path = notebooks_dir.join(&dest_name);

                    if dest_path.exists() && !same_path(&src_path, &dest_path) {
                        let mut counter = 1usize;
                        loop {
                            let candidate_name = format!("{base}_{counter}{ext_with_dot}");
                            let candidate_path = notebooks_dir.join(&candidate_name);
                            if !candidate_path.exists() {
                                dest_name = candidate_name;
                                dest_path = candidate_path;
                                break;
                            }
                            counter += 1;
                        }
                    }

                    if !same_path(&src_path, &dest_path) {
                        if let Err(e) = fs::copy(&src_path, &dest_path) {
                            crate::log_error!(
                                "failed to copy '{}' to '{}': {e}",
                                src_path.display(),
                                dest_path.display()
                            );
                            continue;
                        }
                    }

                    imported_names.push(dest_name.clone());
                    if first_notebook.is_none() && ext_no_dot.eq_ignore_ascii_case("ipynb") {
                        first_notebook = Some(dest_name);
                    }
                }

                if imported_names.is_empty() {
                    return;
                }

                let open_file = first_notebook.or_else(|| {
                    if imported_names.len() == 1 {
                        imported_names.first().cloned()
                    } else {
                        None
                    }
                });

                let _ = app_handle.emit(
                    "app:file-imported",
                    FileImportedPayload {
                        file_names: imported_names,
                        open_file,
                    },
                );
            });
        });
}

pub fn do_export(app: &AppHandle, _state: &BridgeState) {
    let app_handle = app.clone();

    app.dialog()
        .file()
        .set_title("ノートブックのエクスポート先を選択")
        .set_file_name("notebook.ipynb")
        .add_filter("Jupyter Notebook", &["ipynb"])
        .add_filter("Python Script", &["py"])
        .add_filter("すべてのファイル", &["*"])
        .save_file(move |picked| {
            let Some(fp) = picked else {
                return;
            };
            let Some(path) = file_path_to_path_buf(fp) else {
                return;
            };

            let target_path = path.to_string_lossy().into_owned();
            let state = app_handle.state::<BridgeState>();
            if let Ok(mut pending) = state.pending_export_targets.lock() {
                pending.insert(path);
            }

            let _ = app_handle.emit(
                "app:request-export-data",
                RequestExportDataPayload { target_path },
            );
        });
}

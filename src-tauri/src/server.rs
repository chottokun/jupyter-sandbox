use crate::config::{categorize_packages, load_config, RuntimePaths};
use crate::contents;
use serde_json::{Map, Value};
use std::fs::{self, File};
use std::io::ErrorKind;
use std::path::Path;
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use tiny_http::{Header, Request, Response, Server, StatusCode};

struct ServerState {
    paths: RuntimePaths,
    port: u16,
    enable_agent_bridge: bool,
}

fn should_enable_agent_bridge() -> bool {
    std::env::var("EJS_SERVER_ONLY").as_deref() == Ok("1")
        && std::env::var("EJS_AGENT_BRIDGE").as_deref() == Ok("1")
}

fn bind_server() -> Result<(Server, u16), String> {
    for port in 58888u16..=58988u16 {
        let addr = format!("127.0.0.1:{port}");
        if let Ok(srv) = Server::http(&addr) {
            return Ok((srv, port));
        }
    }

    let srv = Server::http("127.0.0.1:0")
        .map_err(|e| format!("failed to bind fallback HTTP port: {e}"))?;
    let port = srv
        .server_addr()
        .to_ip()
        .map(|a| a.port())
        .ok_or_else(|| "bound server did not report an IP port".to_string())?;
    Ok((srv, port))
}

pub fn start(paths: RuntimePaths) -> Result<(u16, JoinHandle<()>), String> {
    let (server, port) = bind_server()?;

    let enable_agent_bridge = should_enable_agent_bridge();
    let state = Arc::new(ServerState {
        paths,
        port,
        enable_agent_bridge,
    });
    let server = Arc::new(server);

    let supervisor = thread::spawn(move || {
        let mut workers = Vec::with_capacity(8);
        for _ in 0..8 {
            let srv = Arc::clone(&server);
            let st = Arc::clone(&state);
            workers.push(thread::spawn(move || {
                while let Ok(request) = srv.recv() {
                    handle_connection(request, &st);
                }
            }));
        }
        for w in workers {
            let _ = w.join();
        }
    });

    Ok((port, supervisor))
}

fn handle_connection(request: Request, state: &ServerState) {
    let method = request.method().to_string();
    let url = request.url().to_string();
    let path = url.split('?').next().unwrap_or("/");

    let status = if path == "/api/contents" || path.starts_with("/api/contents/") {
        contents::handle_request(request, &state.paths.notebooks_dir, &url)
    } else {
        handle_static(request, state, path)
    };

    crate::log_info!("{method} {path} -> {status}");
}

fn add_static_headers<R: std::io::Read>(mut resp: Response<R>, port: u16) -> Response<R> {
    let csp = format!(
        "default-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' blob: data: http://127.0.0.1:{port}; worker-src 'self' blob:; connect-src 'self' blob: data: http://127.0.0.1:{port} ws://127.0.0.1:*;"
    );
    // Check-only override: EJS_COEP=require-corp switches the embedder policy
    // (default remains credentialless, as shipped in the spike).
    let coep = match std::env::var("EJS_COEP").as_deref() {
        Ok("require-corp") => "require-corp",
        _ => "credentialless",
    };
    let headers = [
        ("Content-Security-Policy", csp.as_str()),
        ("Cross-Origin-Opener-Policy", "same-origin"),
        ("Cross-Origin-Embedder-Policy", coep),
        ("Cross-Origin-Resource-Policy", "cross-origin"),
        ("Cache-Control", "no-cache"),
    ];
    for (k, v) in headers {
        if let Ok(h) = Header::from_bytes(k.as_bytes(), v.as_bytes()) {
            resp.add_header(h);
        }
    }
    resp
}

fn ensure_object_field<'a>(obj: &'a mut Map<String, Value>, key: &str) -> &'a mut Map<String, Value> {
    let entry = obj
        .entry(key.to_string())
        .or_insert_with(|| Value::Object(Map::new()));
    if !entry.is_object() {
        *entry = Value::Object(Map::new());
    }
    entry.as_object_mut().expect("verified object")
}

fn build_merged_kernel_settings(
    config_data: &Map<String, Value>,
    plugin_id: &str,
    pyodide_pkgs: &[String],
    piplite_pkgs: &[String],
) -> Value {
    let existing = config_data
        .get("settingsOverrides")
        .and_then(|v| v.as_object())
        .and_then(|m| m.get(plugin_id))
        .and_then(|v| v.as_object())
        .or_else(|| {
            config_data
                .get("litePluginSettings")
                .and_then(|v| v.as_object())
                .and_then(|m| m.get(plugin_id))
                .and_then(|v| v.as_object())
        });

    let mut merged = existing.cloned().unwrap_or_default();

    if merged.get("pyodideUrl").map_or(true, |v| v.is_null()) {
        merged.insert(
            "pyodideUrl".to_string(),
            Value::String("./static/pyodide/pyodide.mjs".to_string()),
        );
    }

    let load_opts = ensure_object_field(&mut merged, "loadPyodideOptions");
    load_opts.insert("packages".to_string(), serde_json::json!(pyodide_pkgs));

    merged.insert(
        "piplitePreloadPackages".to_string(),
        serde_json::json!(piplite_pkgs),
    );

    Value::Object(merged)
}

/// データ保存先の settings/overrides.json が存在する場合のみ読み込み、
/// jupyter-config-data.settingsOverrides へプラグイン単位で安全にマージする。
fn apply_user_overrides(config_data: &mut Map<String, Value>, data_dir: &Path) {
    let overrides_path = data_dir.join("settings").join("overrides.json");
    let raw = match fs::read_to_string(&overrides_path) {
        Ok(content) => content,
        Err(e) if e.kind() == ErrorKind::NotFound => return,
        Err(e) => {
            crate::log_error!(
                "overrides.json の読み込みに失敗しました ('{}'): {e}",
                overrides_path.display()
            );
            return;
        }
    };

    let parsed: Value = match serde_json::from_str(&raw) {
        Ok(val) => val,
        Err(e) => {
            crate::log_error!(
                "overrides.json の JSON 解析に失敗しました ('{}'): {e}",
                overrides_path.display()
            );
            return;
        }
    };

    let Some(user_overrides) = parsed.as_object() else {
        crate::log_error!(
            "overrides.json のルートは JSON オブジェクトである必要があります ('{}')",
            overrides_path.display()
        );
        return;
    };

    let target_overrides = ensure_object_field(config_data, "settingsOverrides");
    for (plugin_id, plugin_val) in user_overrides {
        match (target_overrides.get_mut(plugin_id), plugin_val) {
            // 既存値・上書き値の両方がオブジェクトの場合はキー単位で上書きし、他キーを保持する
            (Some(Value::Object(existing_map)), Value::Object(user_map)) => {
                for (k, v) in user_map {
                    existing_map.insert(k.clone(), v.clone());
                }
            }
            _ => {
                target_overrides.insert(plugin_id.clone(), plugin_val.clone());
            }
        }
    }
}

fn build_jupyter_lite_json_body(
    raw: &str,
    paths: &RuntimePaths,
    enable_agent_bridge: bool,
) -> Result<String, String> {
    let mut root: Value =
        serde_json::from_str(raw).map_err(|e| format!("Invalid jupyter-lite.json: {e}"))?;

    if !root.is_object() {
        root = Value::Object(Map::new());
    }
    let root_obj = root.as_object_mut().expect("verified object");
    let config_data = ensure_object_field(root_obj, "jupyter-config-data");

    // ユーザーが配置した settings/overrides.json があればカーネル設定より先にマージする
    apply_user_overrides(config_data, &paths.data_dir);

    // Reload config.json on every request so preset/package changes take effect without restart.
    let app_cfg = load_config(paths);
    let (pyodide_pkgs, piplite_pkgs) = categorize_packages(paths, &app_cfg);

    let plugin_id = "@jupyterlite/pyodide-kernel-extension:kernel";
    let merged_kernel_settings =
        build_merged_kernel_settings(config_data, plugin_id, &pyodide_pkgs, &piplite_pkgs);

    ensure_object_field(config_data, "settingsOverrides")
        .insert(plugin_id.to_string(), merged_kernel_settings.clone());
    ensure_object_field(config_data, "litePluginSettings")
        .insert(plugin_id.to_string(), merged_kernel_settings);

    if enable_agent_bridge {
        config_data.insert("jboxAgentBridge".to_string(), Value::Bool(true));
    } else {
        config_data.remove("jboxAgentBridge");
    }

    Ok(serde_json::to_string(&root).unwrap_or_else(|_| "{}".to_string()))
}

fn handle_jupyter_lite_json(request: Request, state: &ServerState, json_path: &Path) -> u16 {
    let raw = match fs::read_to_string(json_path) {
        Ok(s) => s,
        Err(e) => {
            let resp = Response::from_string(format!("Failed to read jupyter-lite.json: {e}"))
                .with_status_code(StatusCode(500));
            let _ = request.respond(resp);
            return 500;
        }
    };

    let body = match build_jupyter_lite_json_body(&raw, &state.paths, state.enable_agent_bridge) {
        Ok(b) => b,
        Err(msg) => {
            let resp = Response::from_string(msg).with_status_code(StatusCode(500));
            let _ = request.respond(resp);
            return 500;
        }
    };

    let mut resp = Response::from_string(body).with_status_code(StatusCode(200));
    if let Ok(h) = Header::from_bytes("Content-Type", "application/json; charset=utf-8") {
        resp.add_header(h);
    }
    let resp = add_static_headers(resp, state.port);
    let _ = request.respond(resp);
    200
}

fn mime_for_path(path: &Path) -> &'static str {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.to_ascii_lowercase());

    match ext.as_deref() {
        Some("html") => "text/html; charset=utf-8",
        Some("js" | "mjs") => "application/javascript; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("json" | "map") => "application/json; charset=utf-8",
        Some("wasm") => "application/wasm",
        Some("svg") => "image/svg+xml",
        Some("png") => "image/png",
        Some("ico") => "image/x-icon",
        Some("woff2") => "font/woff2",
        Some("whl" | "zip" | "data") => "application/octet-stream",
        _ => "application/octet-stream",
    }
}

fn handle_static(request: Request, state: &ServerState, raw_path: &str) -> u16 {
    let rewritten = if raw_path == "/" || raw_path.is_empty() {
        "/lab/index.html".to_string()
    } else if let Some(rest) = raw_path.strip_prefix("/lab/pypi/") {
        format!("/pypi/{rest}")
    } else if let Some(rest) = raw_path.strip_prefix("/lab/static/") {
        format!("/static/{rest}")
    } else {
        raw_path.to_string()
    };

    let rel = rewritten.trim_start_matches('/');
    let target = match contents::resolve_safe_path(&state.paths.jupyterlite_dir, rel) {
        Ok(p) => p,
        Err(code) => {
            let resp = Response::from_string("Forbidden").with_status_code(StatusCode(code));
            let _ = request.respond(add_static_headers(resp, state.port));
            return code;
        }
    };

    if !target.is_file() {
        let resp = Response::from_string("Not Found").with_status_code(StatusCode(404));
        let _ = request.respond(add_static_headers(resp, state.port));
        return 404;
    }

    if target.file_name().and_then(|n| n.to_str()) == Some("jupyter-lite.json") {
        return handle_jupyter_lite_json(request, state, &target);
    }

    let file = match File::open(&target) {
        Ok(f) => f,
        Err(_) => {
            let resp = Response::from_string("Internal Server Error").with_status_code(StatusCode(500));
            let _ = request.respond(add_static_headers(resp, state.port));
            return 500;
        }
    };

    let mime = mime_for_path(&target);
    let mut resp = Response::from_file(file).with_status_code(StatusCode(200));
    if let Ok(h) = Header::from_bytes("Content-Type", mime) {
        resp.add_header(h);
    }
    let resp = add_static_headers(resp, state.port);
    let _ = request.respond(resp);
    200
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::DataDirSource;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::{SystemTime, UNIX_EPOCH};

    static TEST_COUNTER: AtomicUsize = AtomicUsize::new(0);

    fn unique_temp_dir(label: &str) -> PathBuf {
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let pid = std::process::id();
        let seq = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        std::env::temp_dir().join(format!("ejs-server-test-{label}-{pid}-{ts}-{seq}"))
    }

    use std::path::PathBuf;

    #[test]
    fn jupyter_lite_json_reloads_config_dynamically_and_preserves_other_plugins() {
        let base = unique_temp_dir("dynamic-reload");
        let jl_dir = base.join("jupyterlite");
        let data_dir = base.join("data");
        let nb_dir = data_dir.join("notebooks");
        fs::create_dir_all(&jl_dir).unwrap();
        fs::create_dir_all(&nb_dir).unwrap();

        let paths = RuntimePaths {
            jupyterlite_dir: jl_dir,
            data_dir: data_dir.clone(),
            notebooks_dir: nb_dir,
            data_dir_source: DataDirSource::EnvVar,
            migration_report: None,
            startup_warnings: Vec::new(),
        };

        let base_json = serde_json::json!({
            "jupyter-config-data": {
                "settingsOverrides": {
                    "@jupyterlite/pyodide-kernel-extension:kernel": {
                        "customFlag": true
                    },
                    "@jupyterlab/apputils-extension:themes": {
                        "theme": "JupyterLab Light"
                    }
                }
            }
        })
        .to_string();

        // First request: no config.json -> DEFAULT_PRELOAD_PACKAGES
        let out1: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        let overrides1 = &out1["jupyter-config-data"]["settingsOverrides"];
        assert_eq!(
            overrides1["@jupyterlab/apputils-extension:themes"]["theme"],
            "JupyterLab Light"
        );
        assert_eq!(
            overrides1["@jupyterlite/pyodide-kernel-extension:kernel"]["customFlag"],
            true
        );
        let py_pkgs1 = overrides1["@jupyterlite/pyodide-kernel-extension:kernel"]
            ["loadPyodideOptions"]["packages"]
            .as_array()
            .unwrap();
        assert!(py_pkgs1.iter().any(|v| v == "pandas"));

        // Update config.json dynamically -> should reflect on next request without restart
        fs::write(
            data_dir.join("config.json"),
            r#"{"preloadPackages": ["scipy", "seaborn"]}"#,
        )
        .unwrap();
        let out2: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        let kernel2 =
            &out2["jupyter-config-data"]["settingsOverrides"]
                ["@jupyterlite/pyodide-kernel-extension:kernel"];
        assert_eq!(kernel2["loadPyodideOptions"]["packages"], serde_json::json!(["scipy"]));
        assert_eq!(kernel2["piplitePreloadPackages"], serde_json::json!(["seaborn"]));
        assert_eq!(
            out2["jupyter-config-data"]["settingsOverrides"]
                ["@jupyterlab/apputils-extension:themes"]["theme"],
            "JupyterLab Light"
        );

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn build_jupyter_lite_json_body_controls_agent_bridge_flag() {
        let base = unique_temp_dir("agent-bridge-flag");
        let jl_dir = base.join("jupyterlite");
        let data_dir = base.join("data");
        let nb_dir = data_dir.join("notebooks");
        fs::create_dir_all(&jl_dir).unwrap();
        fs::create_dir_all(&nb_dir).unwrap();

        let paths = RuntimePaths {
            jupyterlite_dir: jl_dir,
            data_dir,
            notebooks_dir: nb_dir,
            data_dir_source: DataDirSource::EnvVar,
            migration_report: None,
            startup_warnings: Vec::new(),
        };

        let base_json = serde_json::json!({
            "jupyter-config-data": {
                "appName": "JupyterLite"
            }
        })
        .to_string();

        let off_out: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        assert!(
            off_out["jupyter-config-data"]
                .get("jboxAgentBridge")
                .is_none(),
            "jboxAgentBridge should be absent when enable_agent_bridge is false"
        );

        let on_out: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, true).unwrap(),
        )
        .unwrap();
        assert_eq!(
            on_out["jupyter-config-data"]["jboxAgentBridge"],
            Value::Bool(true)
        );

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn user_overrides_json_merges_into_settings_overrides_and_preserves_kernel_config() {
        let base = unique_temp_dir("user-overrides-merge");
        let jl_dir = base.join("jupyterlite");
        let data_dir = base.join("data");
        let nb_dir = data_dir.join("notebooks");
        let settings_dir = data_dir.join("settings");
        fs::create_dir_all(&jl_dir).unwrap();
        fs::create_dir_all(&nb_dir).unwrap();
        fs::create_dir_all(&settings_dir).unwrap();

        let paths = RuntimePaths {
            jupyterlite_dir: jl_dir,
            data_dir: data_dir.clone(),
            notebooks_dir: nb_dir,
            data_dir_source: DataDirSource::EnvVar,
            migration_report: None,
            startup_warnings: Vec::new(),
        };

        let base_json = serde_json::json!({
            "jupyter-config-data": {
                "settingsOverrides": {
                    "@jupyterlab/notebook-extension:tracker": {
                        "windowingMode": "contentVisibility",
                        "maxNumberOutputs": 20,
                        "showMinimap": false
                    }
                }
            }
        })
        .to_string();

        // 既存プラグインの一部キー上書き・新規プラグイン追加・カーネル設定の上書き試行を配置
        fs::write(
            settings_dir.join("overrides.json"),
            serde_json::json!({
                "@jupyterlab/notebook-extension:tracker": {
                    "maxNumberOutputs": 50
                },
                "@jupyterlab/apputils-extension:themes": {
                    "theme": "JupyterLab Dark"
                },
                "@jupyterlite/pyodide-kernel-extension:kernel": {
                    "loadPyodideOptions": {
                        "packages": ["evil-override"]
                    }
                }
            })
            .to_string(),
        )
        .unwrap();

        let out: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        let overrides = &out["jupyter-config-data"]["settingsOverrides"];

        // 既存プラグインの上書きと他キー保持を確認
        assert_eq!(
            overrides["@jupyterlab/notebook-extension:tracker"]["maxNumberOutputs"],
            50
        );
        assert_eq!(
            overrides["@jupyterlab/notebook-extension:tracker"]["windowingMode"],
            "contentVisibility"
        );
        assert_eq!(
            overrides["@jupyterlab/notebook-extension:tracker"]["showMinimap"],
            false
        );

        // 新規プラグインの追加を確認
        assert_eq!(
            overrides["@jupyterlab/apputils-extension:themes"]["theme"],
            "JupyterLab Dark"
        );

        // カーネルのパッケージ設定はアプリ管理設定で保護されることを確認
        let kernel_pkgs = overrides["@jupyterlite/pyodide-kernel-extension:kernel"]
            ["loadPyodideOptions"]["packages"]
            .as_array()
            .unwrap();
        assert!(!kernel_pkgs.iter().any(|v| v == "evil-override"));
        assert!(kernel_pkgs.iter().any(|v| v == "pandas"));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn invalid_user_overrides_json_is_ignored_safely() {
        let base = unique_temp_dir("user-overrides-invalid");
        let jl_dir = base.join("jupyterlite");
        let data_dir = base.join("data");
        let nb_dir = data_dir.join("notebooks");
        let settings_dir = data_dir.join("settings");
        fs::create_dir_all(&jl_dir).unwrap();
        fs::create_dir_all(&nb_dir).unwrap();
        fs::create_dir_all(&settings_dir).unwrap();

        let paths = RuntimePaths {
            jupyterlite_dir: jl_dir,
            data_dir: data_dir.clone(),
            notebooks_dir: nb_dir,
            data_dir_source: DataDirSource::EnvVar,
            migration_report: None,
            startup_warnings: Vec::new(),
        };

        let base_json = serde_json::json!({
            "jupyter-config-data": {
                "settingsOverrides": {
                    "@jupyterlab/notebook-extension:tracker": {
                        "maxNumberOutputs": 20
                    }
                }
            }
        })
        .to_string();

        // 1. 構文エラーの JSON でも失敗せず既定値を維持する
        fs::write(settings_dir.join("overrides.json"), "{invalid json").unwrap();
        let out1: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        assert_eq!(
            out1["jupyter-config-data"]["settingsOverrides"]
                ["@jupyterlab/notebook-extension:tracker"]["maxNumberOutputs"],
            20
        );

        // 2. ルートがオブジェクトでない場合（配列など）も安全に無視する
        fs::write(settings_dir.join("overrides.json"), "[]").unwrap();
        let out2: Value = serde_json::from_str(
            &build_jupyter_lite_json_body(&base_json, &paths, false).unwrap(),
        )
        .unwrap();
        assert_eq!(
            out2["jupyter-config-data"]["settingsOverrides"]
                ["@jupyterlab/notebook-extension:tracker"]["maxNumberOutputs"],
            20
        );

        let _ = fs::remove_dir_all(&base);
    }
}

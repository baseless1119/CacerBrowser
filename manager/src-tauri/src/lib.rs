mod downloader;
mod downloads;
mod install_guard;
mod startup;
mod runtime;
mod fonts;
mod task;
mod update;
mod win_dialog;

use serde_json::Value;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// Absolute project root (the Rust crate lives in <root>/manager/src-tauri).
/// Only the CLI is required here: the interpreter may be the machine-wide
/// Python instead of a bundled runtime.
fn has_runtime_layout(root: &Path) -> bool {
    root.join("core").join("cli.py").is_file()
        || root.join("resources").join("core").join("cli.py").is_file()
}

fn project_root() -> PathBuf {
    // Do not assume the process current directory. A desktop app can be
    // launched from a shortcut, the Start menu, or a different shell folder.
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        candidates.extend(exe.ancestors().map(PathBuf::from));
    }
    if let Ok(dir) = std::env::current_dir() {
        candidates.extend(dir.ancestors().map(PathBuf::from));
    }
    candidates.into_iter().find(|path| has_runtime_layout(path))
        .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

fn bundled_python(root: &Path) -> Option<PathBuf> {
    [
        root.join("runtime").join("python").join("python.exe"),
        root.join("resources").join("runtime").join("python").join("python.exe"),
        root.join(".venv").join("Scripts").join("python.exe"),
    ].into_iter().find(|path| path.is_file())
}

/// Resolve an interpreter through the `py` launcher or `python` on PATH and
/// keep the path it reports, so callers always get a real executable even
/// when those names are shims (e.g. the Microsoft Store alias).
fn probe_python(program: &str, version_flag: Option<&str>) -> Option<PathBuf> {
    let mut cmd = silent_command(program);
    if let Some(flag) = version_flag {
        cmd.arg(flag);
    }
    let output = cmd
        .args(["-c", "import sys;print(sys.executable)"])
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let path = PathBuf::from(String::from_utf8_lossy(&output.stdout).trim());
    path.is_file().then_some(path)
}

/// Interpreters known to the `py` launcher, newest first. Parsing its listing
/// finds installs that are absent from this process's PATH, which happens when
/// Python is installed after the GUI inherited its environment.
fn launcher_paths(text: &str) -> Vec<PathBuf> {
    text.lines()
        .filter_map(|line| {
            // " -V:3.14[-64] *   C:\Program Files\Python314\python.exe"
            let tail = line
                .rsplit(']')
                .next()
                .unwrap_or(line)
                .trim_start_matches(|c: char| c == '*' || c.is_whitespace());
            if tail.to_ascii_lowercase().ends_with("python.exe") {
                Some(PathBuf::from(tail))
            } else {
                None
            }
        })
        .collect()
}

/// `HKEY_*\SOFTWARE\Python\PythonCore\<version>\InstallPath` records every
/// python.org install. Reading it covers interpreters installed without the
/// launcher or without a PATH entry.
fn registry_paths(text: &str) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    let mut in_install_path = false;
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with("HKEY_") {
            in_install_path = line.ends_with("\\InstallPath");
            continue;
        }
        if !in_install_path {
            continue;
        }
        let Some((name, value)) = line.split_once("REG_SZ") else { continue };
        let value = value.trim();
        if value.is_empty() {
            continue;
        }
        let name = name.trim();
        if name.eq_ignore_ascii_case("ExecutablePath") {
            paths.push(PathBuf::from(value));
        } else if name == "(Default)" {
            paths.push(PathBuf::from(value).join("python.exe"));
        }
    }
    paths
}

fn is_windows_store_stub(path: &Path) -> bool {
    path.to_string_lossy()
        .to_ascii_lowercase()
        .contains("\\microsoft\\windowsapps\\")
}

fn where_pythons() -> Vec<PathBuf> {
    let Ok(output) = silent_command("where").arg("python").output() else {
        return Vec::new();
    };
    if !output.status.success() {
        return Vec::new();
    }
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .map(PathBuf::from)
        .filter(|path| path.is_file() && !is_windows_store_stub(path))
        .collect()
}

/// Standard installer locations, newest first, as the last resort for machines
/// that have neither the launcher nor registry entries available.
fn installed_python_dirs() -> Vec<PathBuf> {
    let mut roots = Vec::new();
    let mut direct_candidates = Vec::new();
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        let local_path = PathBuf::from(&local);
        roots.push(local_path.join("Programs").join("Python"));
        roots.push(local_path.join("Python"));
        for conda in ["miniconda3", "anaconda3", "Miniconda3", "Anaconda3"] {
            direct_candidates.push(local_path.join(conda).join("python.exe"));
        }
    }
    if let Ok(profile) = std::env::var("USERPROFILE") {
        let profile_path = PathBuf::from(&profile);
        for conda in ["miniconda3", "anaconda3", "Miniconda3", "Anaconda3", "mambaforge", "miniforge3"] {
            direct_candidates.push(profile_path.join(conda).join("python.exe"));
        }
        roots.push(profile_path.join(".pyenv").join("pyenv-win").join("versions"));
    }
    for variable in ["ProgramFiles", "ProgramFiles(x86)", "ProgramData"] {
        if let Ok(base) = std::env::var(variable) {
            let base_path = PathBuf::from(base);
            roots.push(base_path.clone());
            for conda in ["miniconda3", "anaconda3", "Miniconda3", "Anaconda3"] {
                direct_candidates.push(base_path.join(conda).join("python.exe"));
            }
        }
    }
    roots.push(PathBuf::from("C:\\"));
    let mut found = Vec::new();
    for executable in direct_candidates {
        if executable.is_file() {
            found.push(executable);
        }
    }
    for root in roots {
        let Ok(entries) = std::fs::read_dir(&root) else { continue };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            let is_pyenv_ver = root.to_string_lossy().to_ascii_lowercase().ends_with("pyenv-win\\versions")
                && name.starts_with('3');
            if !(name.starts_with("python3") || name.starts_with("pythoncore-3") || is_pyenv_ver) {
                continue;
            }
            let executable = entry.path().join("python.exe");
            if executable.is_file() {
                found.push(executable);
            }
        }
    }
    found.sort_by_key(|path| {
        std::cmp::Reverse(std::fs::metadata(path).and_then(|data| data.modified()).ok())
    });
    found
}

/// Collect all unique, real Python executables available on this machine,
/// putting `python` on PATH first so a machine that responds to `python` in
/// the terminal is reused directly.
fn system_pythons() -> Vec<PathBuf> {
    let mut candidates = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut push = |path: PathBuf| {
        if !path.is_file() || is_windows_store_stub(&path) {
            return;
        }
        let key = path.to_string_lossy().to_ascii_lowercase();
        if seen.insert(key) {
            candidates.push(path);
        }
    };
    for found in [
        probe_python("python", None),
        probe_python("py", Some("-3")),
        probe_python("python3", None),
        probe_python("py", None),
    ]
    .into_iter()
    .flatten()
    {
        push(found);
    }
    for found in where_pythons() {
        push(found);
    }
    if let Ok(output) = silent_command("py").arg("-0p").output() {
        if output.status.success() {
            for found in launcher_paths(&String::from_utf8_lossy(&output.stdout)) {
                push(found);
            }
        }
    }
    for hive in ["HKCU", "HKLM"] {
        for key in [
            "SOFTWARE\\Python\\PythonCore",
            "SOFTWARE\\WOW6432Node\\Python\\PythonCore",
        ] {
            if let Ok(output) = silent_command("reg")
                .args(["query", &format!("{hive}\\{key}"), "/s"])
                .output()
            {
                if output.status.success() {
                    for found in registry_paths(&String::from_utf8_lossy(&output.stdout)) {
                        push(found);
                    }
                }
            }
        }
    }
    for found in installed_python_dirs() {
        push(found);
    }
    candidates
}

/// Choose the best existing local Python on this machine: prefer one that
/// already has all runtime dependencies installed; otherwise fall back to the
/// first working Python 3 interpreter.
pub(crate) fn best_local_python(root: &Path) -> Option<PathBuf> {
    let code = code_root(root);
    let candidates = system_pythons();
    if candidates.is_empty() {
        return None;
    }
    let mut first_valid: Option<PathBuf> = None;
    for candidate in candidates.iter().take(6) {
        if let Ok((major, minor, _)) = runtime::python_minor_version(candidate) {
            if major == 3 && minor >= 10 {
                if first_valid.is_none() {
                    first_valid = Some(candidate.clone());
                }
                if runtime::missing_dependencies(candidate, &code, Duration::from_secs(6)).is_ok() {
                    return Some(candidate.clone());
                }
            }
        }
    }
    first_valid.or_else(|| candidates.into_iter().next())
}

/// Printed in the environment check so a detected interpreter is visible even
/// when its dependencies are missing.
fn python_version(python: &Path) -> Option<String> {
    let output = silent_command(python)
        .args(["-c", "import sys;print(sys.version.split()[0])"])
        .output()
        .ok()?;
    output.status.success().then(|| {
        String::from_utf8_lossy(&output.stdout).trim().to_string()
    })
}

static PYTHON_CACHE: std::sync::Mutex<Option<PathBuf>> = std::sync::Mutex::new(None);

pub(crate) fn reset_python_cache() {
    if let Ok(mut guard) = PYTHON_CACHE.lock() {
        *guard = None;
    }
}

/// Prefer a user-selected / local-reused venv or bundled runtime; otherwise
/// detect the best machine-wide Python. Cached between polls and cleared on
/// explicit re-check or setup.
fn python_path(root: &Path) -> PathBuf {
    if let Some(path) = runtime::selected_python(root)
        .or_else(|| bundled_python(root))
        .or_else(|| runtime::prepared_python(root))
    {
        return path;
    }
    if let Ok(guard) = PYTHON_CACHE.lock() {
        if let Some(path) = guard.as_ref() {
            if path.is_file() {
                return path.clone();
            }
        }
    }
    let resolved = best_local_python(root).unwrap_or_else(|| PathBuf::from("python"));
    // Do not cache the bare fallback, so installing Python later is picked up
    // by the environment check without restarting the GUI.
    if resolved.is_file() {
        if let Ok(mut guard) = PYTHON_CACHE.lock() {
            *guard = Some(resolved.clone());
        }
    }
    resolved
}

fn cli_path(root: &Path) -> PathBuf {
    let bundled = root.join("resources").join("core").join("cli.py");
    if bundled.is_file() { bundled } else { root.join("core").join("cli.py") }
}

/// Run a probe process with a hard timeout and capture stdout/stderr so
/// callers can report exact errors without hanging the UI.
pub(crate) fn run_output_with_timeout(
    program: &Path,
    args: &[&str],
    cwd: &Path,
    timeout: std::time::Duration,
) -> Option<(bool, String, String)> {
    let mut child = silent_command(program)
        .args(args)
        .current_dir(cwd)
        .env("PYTHONIOENCODING", "utf-8")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .ok()?;
    let mut stdout_pipe = child.stdout.take()?;
    let mut stderr_pipe = child.stderr.take()?;
    let stdout_reader = std::thread::spawn(move || {
        let mut buffer = Vec::new();
        let _ = stdout_pipe.read_to_end(&mut buffer);
        buffer
    });
    let stderr_reader = std::thread::spawn(move || {
        let mut buffer = Vec::new();
        let _ = stderr_pipe.read_to_end(&mut buffer);
        buffer
    });
    let started = std::time::Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() < timeout => {
                std::thread::sleep(std::time::Duration::from_millis(80));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    };
    let stdout = String::from_utf8_lossy(&stdout_reader.join().unwrap_or_default()).into_owned();
    let stderr = String::from_utf8_lossy(&stderr_reader.join().unwrap_or_default()).into_owned();
    Some((status.success(), stdout, stderr))
}

/// Run a probe process with a hard timeout so a hanging interpreter can never
/// stall the UI. Returns `None` on spawn failure or timeout.
fn run_with_timeout(
    program: &Path,
    args: &[&str],
    cwd: &Path,
    timeout: std::time::Duration,
) -> Option<bool> {
    run_output_with_timeout(program, args, cwd, timeout).map(|(ok, _, _)| ok)
}

fn find_camoufox_exe(dir: &Path, depth: usize) -> Option<PathBuf> {
    let exe = dir.join("camoufox.exe");
    if exe.is_file() {
        return Some(exe);
    }
    if depth == 0 {
        return None;
    }
    for entry in std::fs::read_dir(dir).ok()?.flatten() {
        if entry.file_type().map(|kind| kind.is_dir()).unwrap_or(false) {
            if let Some(found) = find_camoufox_exe(&entry.path(), depth - 1) {
                return Some(found);
            }
        }
    }
    None
}

/// Locate an installed engine on disk. Never ask camoufox for its path:
/// `pkgman.get_path` resolves the build and may hit the network.
fn find_engine(root: &Path) -> Option<PathBuf> {
    let mut dirs = vec![
        root.join("runtime").join("camoufox"),
        root.join("resources").join("runtime").join("camoufox"),
    ];
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        dirs.push(PathBuf::from(local).join("camoufox"));
    }
    if let Ok(custom) = std::env::var("CAMOUFOX_INSTALL_DIR") {
        dirs.push(PathBuf::from(custom));
    }
    dirs.into_iter().find_map(|dir| find_camoufox_exe(&dir, 6))
}

fn code_root(root: &Path) -> PathBuf {
    cli_path(root).parent().and_then(|p| p.parent())
        .map(PathBuf::from).unwrap_or_else(|| root.to_path_buf())
}

/// User-owned data lives in one portable `data` folder so the whole
/// directory can be copied to migrate to another machine. Development runs
/// keep it under the repo; packaged builds use `%LOCALAPPDATA%\Cacer`
/// (automatically migrating an existing legacy `ShadowFox` folder once).
fn storage_root(root: &Path) -> PathBuf {
    let base = if has_runtime_layout(root) && root.join("core").join("cli.py").is_file() {
        root.to_path_buf()
    } else if let Ok(local_app_data) = std::env::var("LOCALAPPDATA") {
        let local = PathBuf::from(local_app_data);
        let cacer = local.join("Cacer");
        let legacy = local.join("ShadowFox");
        if !cacer.exists() && legacy.is_dir() {
            let _ = std::fs::rename(&legacy, &cacer);
        }
        if cacer.exists() || !legacy.is_dir() { cacer } else { legacy }
    } else {
        root.to_path_buf()
    };
    let data = base.join("data");
    let _ = std::fs::create_dir_all(&data);
    data
}

fn packs_dir(root: &Path) -> PathBuf {
    let dir = storage_root(root).join("packs");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

/// A Command that never opens a console window on Windows. Without this,
/// every python/reg subprocess flashes a black box over the GUI.
fn silent_command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    #[allow(unused_mut)]
    let mut cmd = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

/// A hung CLI must not pin a blocking-pool thread forever: async commands make
/// repeated operations pile up otherwise. Budgets are per command family.
fn cli_timeout(args: &[&str]) -> Duration {
    match args.first().copied().unwrap_or("") {
        "list" | "status" | "history" | "proxy-sources" | "proxy-nodes"
        | "proxy-discover" | "ext-list" => Duration::from_secs(30),
        "launch" | "stop" | "stop-all" | "cookies" => Duration::from_secs(120),
        "create" | "clone" | "rebuild" | "ext-install" | "ext-import"
        | "proxy-import" => Duration::from_secs(300),
        "export" | "export-all" | "import" | "import-all" | "preview-restore" | "preview-import"
        | "recovery-restore" | "recovery-purge" => Duration::from_secs(900),
        _ => Duration::from_secs(180),
    }
}

fn allow_hard_timeout(args: &[&str]) -> bool {
    // A timed-out read can be repeated. A killed writer cannot run its
    // rollback handlers. Network stages have their own bounded timeouts.
    matches!(args.first().copied().unwrap_or(""),
        "list" | "status" | "history" | "font-requirements" | "proxy-sources"
        | "proxy-nodes" | "proxy-discover" | "ext-list" | "ext-search"
        | "recovery-list" | "preview-restore" | "preview-import")
}

/// Extract a clean human-readable message from CLI stdout/stderr:
/// parse `{"error": "..."}` JSON payloads instead of surfacing raw JSON to users.
fn extract_cli_error(stdout: &str, stderr: &str) -> String {
    if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(stdout.trim()) {
        if let Some(err) = map.get("error").and_then(Value::as_str) {
            let trimmed = err.trim();
            if !trimmed.is_empty() {
                return trimmed.to_string();
            }
        }
    }
    let detail = if stdout.is_empty() {
        stderr.trim().to_string()
    } else if stderr.is_empty() {
        stdout.trim().to_string()
    } else {
        format!("{}\n{}", stdout.trim(), stderr.trim())
    };
    if detail.contains("could not draw a coherent identity") {
        "暂时没有生成符合条件的指纹，请稍后重试".to_string()
    } else if detail.contains("proxy mode requires") {
        "代理模式需要选择节点或填写代理服务器".to_string()
    } else if detail.contains("unsupported os") || detail.contains("unsupported country") {
        format!("身份参数不受支持：{detail}")
    } else if detail.is_empty() {
        "命令执行失败".to_string()
    } else {
        detail
    }
}

fn run_cli(args: &[&str]) -> Result<Value, String> {
    let root = project_root();
    let python = python_path(&root);
    if !python.is_file() {
        return Err("未找到可用的 Python 运行时，请安装 Python 或创建项目 .venv".into());
    }
    let code = code_root(&root);
    let data_root = storage_root(&root);
    let profiles = data_root.join("profiles");
    let mut child = silent_command(&python)
        .arg(code.join("core/bootstrap.py"))
        .arg("--profiles")
        .arg(&profiles)
        .args(args)
        .current_dir(&code)
        .env("PYTHONPATH", &code)
        .env("PYTHONIOENCODING", "utf-8")
        .envs(runtime::prepared_engine(&root).map(|path| ("CACER_ENGINE_DIR", path)))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("failed to run CLI: {e}"))?;

    // Drain both pipes on their own threads; a full pipe buffer would deadlock
    // a plain wait loop once a list gets long.
    let mut stdout_pipe = child.stdout.take().ok_or("无法读取命令输出")?;
    let mut stderr_pipe = child.stderr.take().ok_or("无法读取命令输出")?;
    let stdout_reader = std::thread::spawn(move || {
        let mut buffer = Vec::new();
        let _ = stdout_pipe.read_to_end(&mut buffer);
        buffer
    });
    let stderr_reader = std::thread::spawn(move || {
        let mut buffer = Vec::new();
        let _ = stderr_pipe.read_to_end(&mut buffer);
        buffer
    });

    let timeout = cli_timeout(args);
    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if Instant::now() >= deadline && allow_hard_timeout(args) {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!(
                        "命令执行超时（{} 秒），请检查网络或代理配置",
                        timeout.as_secs()
                    ));
                }
                std::thread::sleep(Duration::from_millis(100));
            }
            Err(e) => {
                let _ = child.kill();
                return Err(format!("failed to wait for CLI: {e}"));
            }
        }
    };
    let stdout = String::from_utf8_lossy(&stdout_reader.join().unwrap_or_default())
        .trim()
        .to_string();
    let stderr = String::from_utf8_lossy(&stderr_reader.join().unwrap_or_default())
        .trim()
        .to_string();
    if !status.success() {
        return Err(extract_cli_error(&stdout, &stderr));
    }
    if stdout.is_empty() {
        return Ok(Value::Null);
    }
    serde_json::from_str(&stdout).map_err(|e| format!("本地服务返回的数据格式有误：{e}"))
}

fn validate_id(id: &str) -> Result<&str, String> {
    let trimmed = id.trim();
    if trimmed.is_empty()
        || trimmed.len() > 128
        || !trimmed.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err("无效环境 ID".into());
    }
    Ok(trimmed)
}

fn is_read_or_stop_cli(cmd: &str) -> bool {
    matches!(
        cmd,
        "list" | "status" | "history" | "proxy-sources" | "proxy-nodes" | "proxy-discover"
            | "ext-list" | "ext-search" | "recovery-list" | "preview-import"
            | "preview-import-all" | "font-requirements" | "stop" | "stop-all"
            | "hibernate" | "hibernate-all"
    )
}

/// Run the CLI off the async worker so URL downloads cannot stall the UI.
async fn run_cli_task(args: Vec<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let cmd = args.first().map(String::as_str).unwrap_or("");
        let _guard = if !is_read_or_stop_cli(cmd) {
            let g = INSTALLING.try_read().map_err(|_| "更新进行中，暂不能修改数据")?;
            if *g {
                return Err("更新进行中，暂不能修改数据".into());
            }
            Some(g)
        } else {
            None
        };
        let refs: Vec<&str> = args.iter().map(|arg| arg.as_str()).collect();
        run_cli(&refs)
    })
    .await
    .map_err(|e| format!("命令执行失败：{e}"))?
}

#[tauri::command]
async fn list_identities() -> Result<Value, String> {
    run_cli_task(vec!["list".into()]).await
}

fn cached_strings(value: &Value) -> Vec<&str> {
    value.as_array().into_iter().flatten().filter_map(Value::as_str).collect()
}

/// Native-Rust read of `profiles/*/identity.json` so the
/// home screen renders all environments immediately without waiting for Python
/// startup or process-table probes. Live running status is reconciled right
/// after by `list_identities`.
fn list_identities_cached_from_dir(profiles_dir: &Path) -> Vec<Value> {
    let Ok(entries) = std::fs::read_dir(profiles_dir) else {
        return Vec::new();
    };
    let mut rows: Vec<(i64, String, String, Value)> = Vec::new();
    for entry in entries.flatten() {
        let dir = entry.path();
        if !dir.is_dir() {
            continue;
        }
        let file = dir.join("identity.json");
        let Ok(raw) = std::fs::read_to_string(&file) else {
            continue;
        };
        let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
            continue;
        };
        let id = entry.file_name().to_string_lossy().into_owned();
        if doc["id"].as_str() != Some(id.as_str()) || !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
            // The authoritative read will describe any damaged records.
            continue;
        }
        let sort_order = doc["sort_order"].as_i64().unwrap_or(0);
        let created_at = doc["created_at"].as_str().unwrap_or("").to_string();
        let os = doc["engine"]["os"]
            .as_str()
            .or_else(|| doc["os"].as_str())
            .unwrap_or("windows");
        let network = &doc["network"];
        let network_mode = network["mode"].as_str().unwrap_or("direct");
        let summary = serde_json::json!({
            "id": id,
            "status": "unknown",
            "name": doc["name"].as_str().unwrap_or(""),
            "note": doc["note"].as_str().unwrap_or(""),
            "os": os,
            "country": doc["geo"]["country"].as_str().unwrap_or(""),
            "locale": doc["geo"]["locale"].as_str().unwrap_or(""),
            "timezone": doc["geo"]["timezone"].as_str().unwrap_or(""),
            "languages": cached_strings(&doc["geo"]["languages"]),
            "created_at": created_at,
            "network_mode": network_mode,
            "proxy_server": network["proxy_server"].as_str(),
            "proxy_source": network["proxy_source"].as_str(),
            "proxy_node": network["proxy_node"].as_str(),
            "ui_locale": doc["launcher"]["ui_locale"].as_str(),
            "memory_cache": doc["launcher"]["memory_cache"].as_bool().unwrap_or(true),
            "disabled_extensions": cached_strings(&doc["disabled_extensions"]),
            "running": false,
            "pid": Value::Null,
            "hibernated": dir.join("hibernated-tabs.json").is_file(),
            "hibernated_tabs": 0,
        });
        rows.push((sort_order, created_at, id, summary));
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)).then_with(|| a.2.cmp(&b.2)));
    rows.into_iter().map(|(_, _, _, v)| v).collect()
}

#[tauri::command]
fn list_identities_cached() -> Result<Value, String> {
    let profiles_dir = storage_root(&project_root()).join("profiles");
    Ok(Value::Array(list_identities_cached_from_dir(&profiles_dir)))
}

#[tauri::command]
fn open_profile_dir(id: String) -> Result<(), String> {
    let trimmed = validate_id(&id)?;
    let dir = storage_root(&project_root()).join("profiles").join(trimmed);
    if !dir.is_dir() {
        return Err("找不到该环境的数据目录".into());
    }
    Command::new("explorer.exe")
        .arg(&dir)
        .spawn()
        .map_err(|e| format!("无法打开环境目录：{e}"))?;
    Ok(())
}

/// Return actionable diagnostics for the first-run screen and support logs.
/// This deliberately does not launch anything; it only checks the local
/// runtime required by the current development distribution.
#[tauri::command]
async fn environment_check(force: Option<bool>) -> Result<Value, String> {
    let force_probe = force.unwrap_or(false);
    tauri::async_runtime::spawn_blocking(move || environment_check_sync_impl(force_probe))
        .await
        .map_err(|e| e.to_string())?
}

fn is_verified_managed_python(root: &Path, python: &Path) -> bool {
    let cache_dir = runtime::cache(root);
    if !python.starts_with(&cache_dir) {
        return false;
    }
    // Check either <cache>/python-<hash>/python.exe or <cache>/local-venv-<hash>/Scripts/python.exe
    let Some(parent) = python.parent() else { return false; };
    if parent.join(".complete").is_file() {
        return true;
    }
    parent.parent().is_some_and(|grand| grand.starts_with(&cache_dir) && grand.join(".complete").is_file())
}

fn environment_check_sync() -> Result<Value, String> {
    environment_check_sync_impl(true)
}

fn environment_check_sync_impl(force_probe: bool) -> Result<Value, String> {
    reset_python_cache();
    let root = project_root();
    let data_root = storage_root(&root);
    let python = python_path(&root);
    let cli = cli_path(&root);
    let profiles = data_root.join("profiles");
    let python_ok = python.is_file();
    let fast_managed = !force_probe && python_ok && is_verified_managed_python(&root, &python);
    let detected_version = if fast_managed {
        runtime::manifest(&root).ok().map(|m| m.python_version)
            .or_else(|| python_version(&python))
    } else {
        python_ok.then(|| python_version(&python)).flatten()
    };
    let cli_ok = cli.is_file();
    let profiles_ok = profiles.is_dir() || std::fs::create_dir_all(&profiles).is_ok();
    let camoufox_exe = find_engine(&root);
    let engine_ok = camoufox_exe.is_some();
    // On startup, skip the heavy 2-3s `import camoufox, playwright` probe for
    // Cacer-managed runtimes that already passed verification (`.complete`).
    // Explicit "重新检查" passes `force=true` to run the full live probe.
    let missing_deps = if !python_ok || fast_managed {
        None
    } else {
        runtime::missing_dependencies(&python, &code_root(&root), std::time::Duration::from_secs(10)).err()
    };
    let camoufox_import_ok = python_ok && missing_deps.is_none();
    let checks = vec![
        serde_json::json!({
            "key": "python",
            "label": "Python 解释器",
            "ok": python_ok,
            "detail": if python_ok {
                match &detected_version {
                    Some(version) => format!("Python {version} · {}", python.display()),
                    None => python.display().to_string(),
                }
            } else {
                "未自动检测到本机 Python。如果本机已安装，请点「选择本地目录」指定 Python 路径；否则可按手动安装说明安装".to_string()
            }
        }),
        serde_json::json!({
            "key": "dependencies",
            "label": "Python 依赖包",
            "ok": camoufox_import_ok,
            "detail": if camoufox_import_ok {
                "该 Python 已安装 camoufox、playwright、fpgen、Pillow、PySocks、PyYAML".to_string()
            } else if python_ok {
                let missing_hint = missing_deps.as_deref().map(|m| format!("（缺少：{m}）")).unwrap_or_default();
                format!("已检测到本机 Python，但缺少运行依赖{missing_hint}。点「一键安装依赖」将复用此 Python 创建独立环境并安装依赖，无需下载完整 Python 包")
            } else {
                "请先选择本机 Python 目录，或手动安装 Python".to_string()
            }
        }),
        serde_json::json!({
            "key": "cli",
            "label": "Cacer CLI",
            "ok": cli_ok,
            "detail": cli.display().to_string()
        }),
        serde_json::json!({
            "key": "profiles",
            "label": "身份数据目录",
            "ok": profiles_ok,
            "detail": profiles.display().to_string()
        }),
        serde_json::json!({
            "key": "engine",
            "label": "Camoufox 浏览器引擎",
            "ok": engine_ok,
            "detail": if let Some(exe) = &camoufox_exe {
                exe.display().to_string()
            } else {
                "浏览器核心缺失，请重新安装当前版本".to_string()
            }
        }),
    ];
    let manifest = runtime::manifest(&root).ok();
    Ok(serde_json::json!({
        "ready": python_ok && cli_ok && profiles_ok && engine_ok && camoufox_import_ok,
        "root": root.display().to_string(),
        "data_root": data_root.display().to_string(),
        "python_detected": python_ok,
        "python_path": python_ok.then(|| python.display().to_string()),
        "python_version": detected_version,
        "dependencies_ready": camoufox_import_ok,
        "fonts_ready": fonts::overview(&root, &serde_json::json!({}))?["ready"],
        "python_size": manifest.as_ref().map(|m| m.python.size),
        "fonts_size": manifest.as_ref().map(|m| m.fonts.as_ref().map(|a| a.size)
            .unwrap_or_else(|| m.font_packs.iter().map(|p| p.asset.size).sum())),
        "manual_commands": runtime::guide(&root).unwrap_or_else(|_| "开发环境：python -m pip install -r requirements-runtime.txt".into()),
        "checks": checks
    }))
}

#[tauri::command]
fn runtime_status() -> runtime::Status { runtime::status() }

#[tauri::command]
fn cancel_runtime() { runtime::cancel(); }

#[tauri::command]
async fn install_runtime(kind: String, proxy: String, font_ids: Option<Vec<String>>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        runtime::operation(|| {
            let root = project_root();
            let path = if kind == "fonts" {
                fonts::install(&root, &font_ids.unwrap_or_default(), &proxy)?
            } else { runtime::install(&root, &kind, &proxy)? };
            if kind == "python" {
                runtime::select_python(&root, &path.join("python.exe").to_string_lossy())?;
            }
            Ok(serde_json::json!({ "path": path }))
        })
    }).await.map_err(|e| e.to_string())?
}

fn font_overview_sync(identity_id: Option<&str>, country: Option<&str>) -> Result<Value, String> {
    let root = project_root();
    if runtime::manifest(&root).is_err() { return fonts::overview(&root, &Value::Null); }
    let request = if let Some(id) = identity_id {
        let valid_id = validate_id(id)?;
        run_cli(&["font-requirements", valid_id])?
    } else {
        serde_json::json!({"country": country, "ui_locale": if country.is_some() { "zh-CN" } else { "" }})
    };
    fonts::overview(&root, &request)
}
#[tauri::command]
async fn font_overview(identity_id: Option<String>, country: Option<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move ||
        font_overview_sync(identity_id.as_deref(), country.as_deref())
    ).await.map_err(|e| e.to_string())?
}
#[tauri::command]
fn download_settings() -> Result<runtime::DownloadSettings, String> { runtime::download_settings(&project_root()) }

#[tauri::command]
fn save_download_settings(settings: runtime::DownloadChange) -> Result<(), String> {
    runtime::update_download_settings(&project_root(), settings)
}

#[tauri::command]
async fn test_download_proxy(proxy: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || runtime::test_proxy(&proxy))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn import_runtime_archive(path: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        runtime::operation(|| runtime::import_archive(&project_root(), &path))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn open_runtime_downloads_dir() -> Result<Value, String> {
    let dir = runtime::downloads_dir(&project_root());
    std::fs::create_dir_all(&dir).map_err(|e| format!("无法创建下载缓存目录：{e}"))?;
    Command::new("explorer.exe")
        .arg(&dir)
        .spawn()
        .map_err(|e| format!("无法打开下载缓存目录：{e}"))?;
    Ok(serde_json::json!({ "dir": dir.display().to_string() }))
}

#[tauri::command]
async fn select_python(path: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        runtime::operation(|| {
            runtime::select_python(&project_root(), &path)?;
            environment_check_sync()
        })
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn setup_local_python(path: Option<String>, proxy: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        runtime::operation(|| {
            let root = project_root();
            let executable = runtime::setup_local_python(&root, path.as_deref(), &proxy)?;
            Ok(serde_json::json!({
                "path": executable,
                "environment": environment_check_sync()?,
            }))
        })
    }).await.map_err(|e| e.to_string())?
}

/// One-click full runtime initialization:
/// 1) Ensure Python + dependencies (prefer local Python >=3.10 venv; if absent or
///    pip fails on packaged builds, fall back to downloading standalone python-runtime.zip).
/// 2) Ensure the base font pack is installed on packaged builds so the first launch
///    doesn't hit another setup gate for basic UI glyphs.
#[tauri::command]
async fn prepare_runtime(proxy: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        runtime::operation(|| {
            let root = project_root();
            let env = environment_check_sync()?;
            let py_ready = env["python_detected"].as_bool().unwrap_or(false)
                && env["dependencies_ready"].as_bool().unwrap_or(false);
            let has_manifest = runtime::manifest(&root).is_ok();

            if !py_ready {
                let mut configured = false;
                if best_local_python(&root).is_some() {
                    runtime::progress("步骤 1/2：正在复用本机 Python 配置依赖…", 0, 0);
                    match runtime::setup_local_python(&root, None, &proxy) {
                        Ok(_) => { configured = true; }
                        Err(err) => {
                            runtime::cancelled()?;
                            if !has_manifest {
                                return Err(err);
                            }
                            runtime::progress("本机 Python 配置失败，改为下载独立运行时…", 0, 0);
                        }
                    }
                }
                if !configured {
                    if !has_manifest {
                        return Err("未检测到本机 Python，且当前开发环境无独立运行时包".into());
                    }
                    runtime::progress("步骤 1/2：正在下载独立 Python 运行时…", 0, 0);
                    let path = runtime::install(&root, "python", &proxy)?;
                    runtime::select_python(&root, &path.join("python.exe").to_string_lossy())?;
                }
            }

            runtime::cancelled()?;
            if has_manifest {
                let base_ready = fonts::overview(&root, &serde_json::json!({}))
                    .ok()
                    .and_then(|v| v["ready"].as_bool())
                    .unwrap_or(true);
                if !base_ready {
                    runtime::progress("步骤 2/2：正在准备基础字体…", 0, 0);
                    let _ = fonts::install(&root, &["base".into()], &proxy)?;
                }
            }

            Ok(serde_json::json!({
                "environment": environment_check_sync()?,
            }))
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn pick_python_path(kind: String) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || runtime::pick_python_location(&kind))
        .await
        .map_err(|e| e.to_string())?
}

fn default_dialog_dir(preset: Option<&str>) -> Option<String> {
    match preset {
        Some("downloads") => std::env::var("USERPROFILE")
            .ok()
            .map(|home| PathBuf::from(home).join("Downloads"))
            .filter(|dir| dir.is_dir())
            .map(|dir| dir.to_string_lossy().into_owned()),
        Some("packs") => Some(packs_dir(&project_root()).to_string_lossy().into_owned()),
        Some("data") => Some(storage_root(&project_root()).to_string_lossy().into_owned()),
        Some(other) if !other.trim().is_empty() => Some(other.trim().to_string()),
        _ => None,
    }
}

#[tauri::command]
async fn pick_dialog(
    kind: String,
    title: Option<String>,
    filter: Option<String>,
    default_name: Option<String>,
    default_dir: Option<String>,
) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let resolved_dir = default_dialog_dir(default_dir.as_deref());
        runtime::pick_dialog(
            &kind,
            title.as_deref(),
            filter.as_deref(),
            default_name.as_deref(),
            resolved_dir.as_deref(),
        )
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn reveal_path(path: String) -> Result<(), String> {
    let trimmed = path.trim().trim_matches('"');
    if trimmed.is_empty() {
        return Err("路径不能为空".into());
    }
    let target = PathBuf::from(trimmed);
    if target.is_file() {
        Command::new("explorer.exe")
            .arg(format!("/select,{}", target.display()))
            .spawn()
            .map_err(|e| format!("无法打开所在文件夹：{e}"))?;
        return Ok(());
    }
    let dir = if target.is_dir() {
        target
    } else if let Some(parent) = target.parent().filter(|p| p.is_dir()) {
        parent.to_path_buf()
    } else {
        return Err(format!("路径不存在：{}", target.display()));
    };
    Command::new("explorer.exe")
        .arg(&dir)
        .spawn()
        .map_err(|e| format!("无法打开文件夹：{e}"))?;
    Ok(())
}

#[tauri::command]
fn open_path(path: String) -> Result<(), String> {
    let trimmed = path.trim().trim_matches('"');
    if trimmed.is_empty() {
        return Err("路径不能为空".into());
    }
    let target = PathBuf::from(trimmed);
    if !target.exists() {
        return Err(format!("文件不存在：{}", target.display()));
    }
    Command::new("explorer.exe")
        .arg(&target)
        .spawn()
        .map_err(|e| format!("无法打开文件：{e}"))?;
    Ok(())
}

#[tauri::command]
async fn create_identity(req: Value) -> Result<Value, String> {
    let name = req["name"].as_str().unwrap_or("").trim().to_string();
    if name.is_empty() {
        return Err("名称必填".into());
    }
    let os = req["os"].as_str().unwrap_or("");
    let country = req["country"].as_str().unwrap_or("");
    let network = req["network"].as_str().unwrap_or("direct");
    let proxy_server = req["proxy_server"].as_str().unwrap_or("");
    let proxy_source = req["proxy_source"].as_str().unwrap_or("");
    let proxy_node = req["proxy_node"].as_str().unwrap_or("");
    let note = req["note"].as_str().unwrap_or("");
    let ui_locale = req["ui_locale"].as_str().unwrap_or("zh-CN");
    let memory_cache = req["memory_cache"].as_bool().unwrap_or(true);

    // Country-filtered fingerprint draws can legitimately miss several times;
    // use a larger budget for GUI creation so users do not see intermittent
    // `CLI rc=1` failures.
    let mut args: Vec<String> = vec![
        "create".into(),
        "--network".into(),
        network.to_string(),
        "--max-draws".into(),
        "80".into(),
    ];
    if !os.is_empty() {
        args.push(format!("--os={os}"));
    }
    if !country.is_empty() {
        args.push(format!("--country={country}"));
    }
    if !proxy_server.is_empty() {
        args.push(format!("--proxy-server={proxy_server}"));
    }
    if !proxy_source.is_empty() && !proxy_node.is_empty() {
        args.push(format!("--proxy-source={proxy_source}"));
        args.push(format!("--proxy-node={proxy_node}"));
    }
    if !note.is_empty() {
        args.push(format!("--note={note}"));
    }
    args.push(format!("--ui-locale={ui_locale}"));
    if !memory_cache {
        args.push("--no-memory-cache".into());
    }
    args.push("--".into());
    args.push(name);
    run_cli_task(args).await
}

#[tauri::command]
fn system_proxy() -> Result<Value, String> {
    // Read the Windows user proxy (WinINET) so the GUI can prefill
    // "use system proxy" for new identities.
    let reg = Path::new("reg");
    let cwd = Path::new(".");
    let server = run_output_with_timeout(
        reg,
        &[
            "query",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            "/v",
            "ProxyServer",
        ],
        cwd,
        Duration::from_secs(5),
    )
    .map(|(_, stdout, _)| {
        stdout
            .lines()
            .find(|l| l.contains("ProxyServer"))
            .and_then(|l| l.split("REG_SZ").nth(1))
            .map(|s| s.trim().to_string())
            .unwrap_or_default()
    })
    .unwrap_or_default();
    let enabled = run_output_with_timeout(
        reg,
        &[
            "query",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            "/v",
            "ProxyEnable",
        ],
        cwd,
        Duration::from_secs(5),
    )
    .map(|(_, stdout, _)| {
        stdout
            .lines()
            .find(|l| l.contains("ProxyEnable"))
            .and_then(|l| l.split("REG_DWORD").nth(1))
            .map(|s| s.trim().eq_ignore_ascii_case("0x1"))
            .unwrap_or(false)
    })
    .unwrap_or(false);
    Ok(serde_json::json!({ "enabled": enabled, "server": server }))
}

fn push_extension_selection(req: &Value, args: &mut Vec<String>) -> Result<(), String> {
    let Some(value) = req.get("disabled_extensions") else { return Ok(()) };
    let slugs = value.as_array().ok_or("扩展选择格式错误")?.iter()
        .map(|item| item.as_str().filter(|s| !s.trim().is_empty() && !s.contains(','))
            .ok_or("扩展名称格式错误"))
        .collect::<Result<Vec<_>, _>>()?;
    // Omitted means keep the existing selection, explicitly empty means clear.
    args.push(format!("--disabled-extensions={}", slugs.join(",")));
    Ok(())
}

fn push_edit_options(req: &Value, args: &mut Vec<String>) -> Result<(), String> {
    let name = req["name"].as_str().unwrap_or("");
    let note = req["note"].as_str();
    let network = req["network"].as_str().unwrap_or("");
    let proxy_server = req["proxy_server"].as_str();
    let proxy_source = req["proxy_source"].as_str();
    let proxy_node = req["proxy_node"].as_str();
    let clear_proxy = req["clear_proxy"].as_bool().unwrap_or(false);
    let ui_locale = req["ui_locale"].as_str();
    let memory_cache = req["memory_cache"].as_bool();

    push_extension_selection(req, args)?;
    if !name.is_empty() {
        args.push(format!("--name={name}"));
    }
    // Always forward the note (possibly empty) so it can be cleared.
    if let Some(value) = note {
        args.push(format!("--note={value}"));
    }
    if !network.is_empty() {
        args.push(format!("--network={network}"));
    }
    if let Some(locale) = ui_locale {
        args.push(format!("--ui-locale={locale}"));
    }
    if let Some(cache) = memory_cache {
        args.push(if cache { "--memory-cache".to_string() } else { "--no-memory-cache".to_string() });
    }
    // Empty strings explicitly clear a previous subscription selection.
    if let Some(source) = proxy_source {
        args.push(format!("--proxy-source={source}"));
    }
    if let Some(node) = proxy_node {
        args.push(format!("--proxy-node={node}"));
    }
    if clear_proxy {
        args.push("--clear-proxy".into());
    } else if let Some(server) = proxy_server {
        // Only touch routing when the frontend actually sent the field: edits
        // made while the browser is running carry name/note only.
        args.push(format!("--proxy-server={server}"));
    }
    Ok(())
}

#[tauri::command]
async fn edit_identity(id: String, req: Value) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    let mut args = vec!["edit".into(), valid_id];
    push_edit_options(&req, &mut args)?;
    run_cli_task(args).await
}

#[tauri::command]
async fn reorder_identities(ids: Vec<String>) -> Result<Value, String> {
    if ids.is_empty() {
        return Err("排序列表不能为空".into());
    }
    for id in &ids {
        validate_id(id)?;
    }
    run_cli_task(vec!["reorder".into(), format!("--ids={}", ids.join(","))]).await
}

#[tauri::command]
async fn export_cookies(id: String, output: String) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    if output.trim().is_empty() { return Err("导出路径不能为空".into()); }
    run_cli_task(vec![
        "cookies".into(),
        valid_id,
        format!("--output={}", output.trim()),
    ])
    .await
}

#[tauri::command]
async fn import_cookies(id: String, input: String) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    if input.trim().is_empty() { return Err("请选择 Cookie 文件".into()); }
    run_cli_task(vec![
        "cookies-import".into(),
        valid_id,
        format!("--input={}", input.trim()),
    ])
    .await
}

#[tauri::command]
async fn rebuild_identity(id: String, os: String, country: String, req: Option<Value>) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    let mut args: Vec<String> =
        vec!["rebuild".into(), valid_id, "--max-draws".into(), "80".into()];
    if let Some(edits) = req {
        push_edit_options(&edits, &mut args)?;
    }
    if !os.is_empty() {
        args.push(format!("--os={os}"));
    }
    if !country.is_empty() {
        args.push(format!("--country={country}"));
    }
    run_cli_task(args).await
}

#[tauri::command]
async fn clone_identity(id: String, name: String) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    let name = name.trim();
    if name.is_empty() {
        return Err("新环境名称不能为空".into());
    }
    run_cli_task(vec!["clone".into(), "--".into(), valid_id, name.to_string()]).await
}

#[tauri::command]
async fn delete_identity(id: String, purge: bool) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    if purge {
        run_cli_task(vec!["delete".into(), valid_id, "--purge-profile".into()]).await
    } else {
        run_cli_task(vec!["delete".into(), valid_id]).await
    }
}

#[tauri::command]
async fn recovery_list() -> Result<Value, String> {
    run_cli_task(vec!["recovery-list".into()]).await
}

#[tauri::command]
async fn recovery_restore(kind: String, key: String, as_copy: bool, archive: Option<String>) -> Result<Value, String> {
    let mut args = vec!["recovery-restore".into(), kind, key];
    if as_copy { args.push("--as-copy".into()); }
    if let Some(file) = archive { args.extend(["--archive".into(), file]); }
    run_cli_task(args).await
}

#[tauri::command]
async fn recovery_purge(kind: String, key: String) -> Result<Value, String> {
    run_cli_task(vec!["recovery-purge".into(), kind, key]).await
}

// Do not let the same manager start a new helper between the last runtime
// check and the updater taking over. The write side stays closed until exit.
static INSTALLING: std::sync::RwLock<bool> = std::sync::RwLock::new(false);

#[tauri::command]
async fn launch_identity(id: String) -> Result<Value, String> {
    let check_id = id.clone();
    let plan = tauri::async_runtime::spawn_blocking(move ||
        font_overview_sync(Some(&check_id), None)
    ).await.map_err(|e| e.to_string())??;
    if plan["ready"] != true {
        return Err("该环境需要的字体尚未下载，请在字体库中准备后再启动".into());
    }
    // The Python CLI supervises the detached browser helper. Returning after
    // the helper publishes `starting` keeps the Tauri UI responsive; the
    // frontend refresh loop observes the later `running` state.
    tauri::async_runtime::spawn_blocking(move || {
        let guard = INSTALLING.try_read().map_err(|_| "更新进行中，暂不能启动环境")?;
        if *guard {
            return Err("更新进行中，暂不能启动环境".into());
        }
        run_cli(&["launch", &id, "--no-wait"])
    }).await.map_err(|e| format!("命令执行失败：{e}"))?
}

#[tauri::command]
async fn stop_identity(id: String) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    run_cli_task(vec!["stop".into(), valid_id]).await
}

#[tauri::command]
async fn stop_all_identities() -> Result<Value, String> {
    run_cli_task(vec!["stop-all".into()]).await
}

#[tauri::command]
async fn hibernate_identity(id: String) -> Result<Value, String> {
    let valid_id = validate_id(&id)?.to_string();
    run_cli_task(vec!["hibernate".into(), valid_id]).await
}

#[tauri::command]
async fn hibernate_all_identities() -> Result<Value, String> {
    run_cli_task(vec!["hibernate-all".into()]).await
}

#[tauri::command]
async fn runtime_prefs(performance_mode: Option<String>) -> Result<Value, String> {
    let mut args = vec!["runtime-prefs".into()];
    if let Some(mode) = performance_mode.filter(|s| !s.trim().is_empty()) {
        args.push(format!("--performance-mode={}", mode.trim()));
    }
    run_cli_task(args).await
}

fn manager_prefs_path(root: &Path) -> PathBuf {
    storage_root(root).join("manager-prefs.json")
}

fn load_manager_prefs_raw(root: &Path) -> Value {
    let path = manager_prefs_path(root);
    std::fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| serde_json::json!({ "close_to_tray": false }))
}

#[tauri::command]
fn manager_prefs() -> Value {
    load_manager_prefs_raw(&project_root())
}

#[tauri::command]
fn save_manager_prefs(close_to_tray: bool) -> Result<Value, String> {
    let root = project_root();
    let path = manager_prefs_path(&root);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let payload = serde_json::json!({ "close_to_tray": close_to_tray });
    let bytes = serde_json::to_vec_pretty(&payload).map_err(|e| e.to_string())?;
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    std::fs::write(&tmp, bytes).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, &path).map_err(|e| {
        let _ = std::fs::remove_file(&tmp);
        e.to_string()
    })?;
    Ok(payload)
}

#[cfg(windows)]
fn trim_working_set() {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> isize;
        fn SetProcessWorkingSetSize(h_process: isize, min: usize, max: usize) -> i32;
    }
    unsafe {
        let _ = SetProcessWorkingSetSize(GetCurrentProcess(), usize::MAX, usize::MAX);
    }
}

#[cfg(not(windows))]
fn trim_working_set() {}

#[tauri::command]
fn hide_to_tray(app: tauri::AppHandle) -> Result<(), String> {
    use tauri::Manager;
    if let Some(win) = app.get_webview_window("main") {
        win.hide().map_err(|e| e.to_string())?;
        trim_working_set();
    }
    Ok(())
}

// ------------------------------------------------------- proxy subscriptions

#[tauri::command]
async fn proxy_sources() -> Result<Value, String> {
    run_cli_task(vec!["proxy-sources".into()]).await
}

#[tauri::command]
async fn proxy_nodes(source: String) -> Result<Value, String> {
    if source.trim().is_empty() {
        return Err("请先选择订阅".into());
    }
    run_cli_task(vec![
        "proxy-nodes".into(),
        format!("--source={}", source.trim()),
    ])
    .await
}

/// Async: subscription URLs are fetched over the network.
#[tauri::command]
async fn proxy_import(
    kind: String, value: String, name: String, label: String,
    conflict: Option<String>, expected: Option<String>,
) -> Result<Value, String> {
    let value = value.trim();
    if value.is_empty() {
        return Err("订阅内容不能为空".into());
    }
    let mut args: Vec<String> = vec![
        "proxy-import".into(),
        format!("--conflict={}", conflict.unwrap_or_else(|| "copy".into())),
        format!("--kind={kind}"),
        format!("--value={value}"),
    ];
    if let Some(revision) = expected.filter(|s| !s.is_empty()) {
        args.push(format!("--expected={revision}"));
    }
    if !name.trim().is_empty() {
        args.push(format!("--name={}", name.trim()));
    }
    if !label.trim().is_empty() {
        args.push(format!("--label={}", label.trim()));
    }
    run_cli_task(args).await
}

#[tauri::command]
async fn proxy_rename(source: String, label: String) -> Result<Value, String> {
    if source.trim().is_empty() {
        return Err("请先选择订阅".into());
    }
    let mut args: Vec<String> = vec![
        "proxy-rename".into(),
        format!("--source={}", source.trim()),
    ];
    if !label.trim().is_empty() {
        args.push(format!("--label={}", label.trim()));
    }
    run_cli_task(args).await
}

#[tauri::command]
async fn proxy_delete(source: String) -> Result<Value, String> {
    if source.trim().is_empty() {
        return Err("请先选择订阅".into());
    }
    run_cli_task(vec![
        "proxy-delete".into(),
        format!("--source={}", source.trim()),
    ])
    .await
}

#[tauri::command]
async fn proxy_refresh(source: String) -> Result<Value, String> {
    if source.trim().is_empty() {
        return Err("请先选择订阅".into());
    }
    run_cli_task(vec![
        "proxy-refresh".into(),
        format!("--source={}", source.trim()),
    ])
    .await
}

#[tauri::command]
async fn proxy_set_core(path: String) -> Result<Value, String> {
    if path.trim().is_empty() {
        return Err("内核路径不能为空".into());
    }
    run_cli_task(vec![
        "proxy-set-core".into(),
        format!("--path={}", path.trim()),
    ])
    .await
}

#[tauri::command]
async fn clash_configs() -> Result<Value, String> {
    run_cli_task(vec!["proxy-discover".into()]).await
}

// ---------------------------------------------------------- extension center

#[tauri::command]
async fn ext_list() -> Result<Value, String> {
    run_cli_task(vec!["ext-list".into()]).await
}

/// Async: the AMO search API is a network call.
#[tauri::command]
async fn ext_search(query: String, limit: usize) -> Result<Value, String> {
    let query = query.trim();
    if query.is_empty() {
        return Err("搜索关键词不能为空".into());
    }
    run_cli_task(vec![
        "ext-search".into(),
        format!("--query={query}"),
        "--limit".into(),
        limit.clamp(1, 40).to_string(),
    ])
    .await
}

/// Async: downloads the XPI from addons.mozilla.org.
#[tauri::command]
async fn ext_install(slug: String) -> Result<Value, String> {
    let slug = slug.trim();
    if slug.is_empty() {
        return Err("扩展标识不能为空".into());
    }
    run_cli_task(vec!["ext-install".into(), format!("--slug={slug}")]).await
}

/// Async: reads/extracts a local XPI or extension folder.
#[tauri::command]
async fn ext_import(path: String) -> Result<Value, String> {
    let path = path.trim();
    if path.is_empty() {
        return Err("请选择扩展安装包或文件夹".into());
    }
    run_cli_task(vec!["ext-import".into(), "--path".into(), path.to_string()]).await
}

#[tauri::command]
async fn ext_remove(slug: String) -> Result<Value, String> {
    let slug = slug.trim();
    if slug.is_empty() {
        return Err("扩展标识不能为空".into());
    }
    run_cli_task(vec!["ext-remove".into(), "--slug".into(), slug.to_string()]).await
}

// -------------------------------------------------- portable data + packs

/// The one folder that holds every user-owned file. The GUI shows this path
/// and offers to open it, so migration means copying a single directory.
#[tauri::command]
fn data_overview() -> Result<Value, String> {
    let root = project_root();
    let data = storage_root(&root);
    let packs = packs_dir(&root);
    let mut items = Vec::new();
    if let Ok(entries) = std::fs::read_dir(&packs) {
        for entry in entries.flatten() {
            let path = entry.path();
            let is_pack = path
                .extension()
                .and_then(|ext| ext.to_str())
                .map(|ext| ext.eq_ignore_ascii_case("sfx"))
                .unwrap_or(false);
            if !is_pack {
                continue;
            }
            let meta = entry.metadata().ok();
            let modified = meta
                .as_ref()
                .and_then(|m| m.modified().ok())
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs())
                .unwrap_or(0);
            items.push(serde_json::json!({
                "name": path.file_name().and_then(|n| n.to_str()).unwrap_or_default(),
                "size": meta.as_ref().map(|m| m.len()).unwrap_or(0),
                "modified": modified,
            }));
        }
    }
    items.sort_by(|a, b| b["modified"].as_u64().cmp(&a["modified"].as_u64()));
    Ok(serde_json::json!({
        "dir": data.display().to_string(),
        "packs_dir": packs.display().to_string(),
        "packs": items,
    }))
}

fn safe_stem(name: &str) -> String {
    let cleaned: String = name
        .chars()
        .map(|c| match c {
            '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' => '_',
            c if c.is_control() => '_',
            c => c,
        })
        .collect();
    let trimmed = cleaned.trim().trim_matches('.').trim().to_string();
    if trimmed.is_empty() { "identity".to_string() } else { trimmed }
}

/// Export into a user-chosen path, or fall back to the managed packs folder.
#[tauri::command]
async fn export_pack(id: String, name: String, output: Option<String>) -> Result<Value, String> {
    let target = if let Some(custom) = output.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        PathBuf::from(custom.trim_matches('"'))
    } else {
        let packs = packs_dir(&project_root());
        let stem = safe_stem(if name.trim().is_empty() { &id } else { name.trim() });
        let mut path = packs.join(format!("{stem}.sfx"));
        if path.exists() {
            let short: String = id.chars().take(8).collect();
            path = packs.join(format!("{stem}-{short}.sfx"));
        }
        path
    };
    let target_text = target.to_string_lossy().to_string();
    let mut value = run_cli_task(vec!["export".into(), id, target_text.clone()]).await?;
    if let Some(obj) = value.as_object_mut() {
        obj.insert("file".into(), serde_json::json!(target_text));
    }
    Ok(value)
}

fn pack_path(file: &str) -> Result<String, String> {
    let file = file.trim().trim_matches('"');
    if file.is_empty() {
        return Err("请选择身份包".into());
    }
    let candidate = PathBuf::from(file);
    let path = if candidate.is_absolute() {
        if !candidate.is_file() {
            return Err(format!("找不到身份包：{}", candidate.display()));
        }
        candidate
    } else {
        if file.contains('/') || file.contains('\\') {
            return Err("身份包名称不合法".into());
        }
        let managed = packs_dir(&project_root()).join(file);
        if !managed.is_file() {
            return Err(format!("找不到身份包：{}", managed.display()));
        }
        managed
    };
    Ok(path.to_string_lossy().into_owned())
}

#[tauri::command]
async fn preview_pack(file: String) -> Result<Value, String> {
    run_cli_task(vec!["preview-import".into(), pack_path(&file)?]).await
}

#[tauri::command]
async fn import_pack(file: String, token: String) -> Result<Value, String> {
    run_cli_task(vec!["import".into(), pack_path(&file)?, "--token".into(), token]).await
}

/// Whole-data migration: one zip holding every environment (including saved
/// logins), subscription, setting and the launch history. A bare file name is
/// resolved to the user's Downloads folder by the CLI.
#[tauri::command]
async fn export_all_data(archive: String) -> Result<Value, String> {
    let archive = archive.trim();
    if archive.is_empty() {
        return Err("请填写导出文件名".into());
    }
    run_cli_task(vec![
        "export-all".into(),
        "--archive".into(),
        archive.to_string(),
    ])
    .await
}

#[tauri::command]
async fn preview_restore(archive: String) -> Result<Value, String> {
    run_cli_task(vec!["preview-restore".into(), "--archive".into(), archive]).await
}

#[tauri::command]
async fn import_all_data(archive: String, token: String) -> Result<Value, String> {
    let archive = archive.trim();
    if archive.is_empty() {
        return Err("请填写数据包路径".into());
    }
    run_cli_task(vec![
        "import-all".into(),
        "--archive".into(),
        archive.to_string(),
        "--token".into(),
        token,
    ])
    .await
}

#[tauri::command]
fn open_data_dir() -> Result<Value, String> {
    let dir = storage_root(&project_root());
    std::fs::create_dir_all(&dir).map_err(|e| format!("无法创建数据目录：{e}"))?;
    Command::new("explorer.exe")
        .arg(&dir)
        .spawn()
        .map_err(|e| format!("无法打开数据目录：{e}"))?;
    Ok(serde_json::json!({ "dir": dir.display().to_string() }))
}

#[tauri::command]
async fn launch_history(limit: usize) -> Result<Value, String> {
    let limit = limit.clamp(1, 500).to_string();
    run_cli_task(vec!["history".into(), "--limit".into(), limit]).await
}

#[tauri::command]
async fn list_downloads() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(|| downloads::list(&storage_root(&project_root())).map(Value::Array))
        .await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn clear_downloads(ids: Vec<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        downloads::clear(&storage_root(&project_root()), ids)
            .map(|removed| serde_json::json!({ "ok": true, "removed": removed }))
    }).await.map_err(|e| e.to_string())?
}

// ------------------------------------------------------------ self update

/// Keep the official GitHub API request off the async worker.
#[tauri::command]
async fn check_update() -> Result<update::UpdateInfo, String> {
    tauri::async_runtime::spawn_blocking(|| update::check(&project_root()))
        .await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn download_update(expected: String) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || update::download(&project_root(), &expected))
        .await.map_err(|e| e.to_string())?
}

#[tauri::command]
fn update_status() -> update::Status { update::status() }

#[tauri::command]
fn cancel_update() { update::cancel(); }

/// Start the downloaded installer (which keeps the directory page editable)
/// and close the running app so the installer can replace its files.
#[tauri::command]
async fn install_update(app: tauri::AppHandle, expected: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let mut guard = INSTALLING.try_write().map_err(|_| "正在启动环境或安装更新，请稍后重试")?;
        if *guard {
            return Err("更新已经开始".into());
        }
        let root = project_root();
        if runtime::status().busy || update::status().busy {
            return Err("请等待资源或更新包准备完毕".into());
        }
        let _data_lock = install_guard::lock_when_idle(&storage_root(&root))?;
        update::install(&root, &expected)?;
        *guard = true;
        Ok(())
    })
        .await.map_err(|e| e.to_string())??;
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(400));
        app.exit(0);
    });
    Ok(())
}

static STARTUP_ACKNOWLEDGED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

#[tauri::command]
async fn update_startup() -> Result<Option<Value>, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let root = project_root();
        if let Ok(session) = std::env::var("CACER_UPDATE_SESSION") {
            if !STARTUP_ACKNOWLEDGED.load(std::sync::atomic::Ordering::SeqCst) {
                startup::acknowledge(&root, &session)?;
                STARTUP_ACKNOWLEDGED.store(true, std::sync::atomic::Ordering::SeqCst);
            }
            Ok(None)
        } else {
            Ok(startup::notice(&root, &storage_root(&root)))
        }
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn inactive_caches() -> Result<Vec<Value>, String> {
    tauri::async_runtime::spawn_blocking(|| runtime::inactive_caches(&project_root()))
        .await.map_err(|e| e.to_string())?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    use tauri::Manager;
    tauri::Builder::default()
        .setup(|app| {
            use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
            use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
            let show_item = MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>)?;
            let hibernate_item = MenuItem::with_id(app, "hibernate_all", "休眠全部环境", true, None::<&str>)?;
            let stop_item = MenuItem::with_id(app, "stop_all", "停止全部环境", true, None::<&str>)?;
            let sep = PredefinedMenuItem::separator(app)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出 Cacer", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show_item, &hibernate_item, &stop_item, &sep, &quit_item])?;
            let mut builder = TrayIconBuilder::with_id("cacer-tray")
                .menu(&menu)
                .tooltip("Cacer 隐私浏览工作台")
                .show_menu_on_left_click(false)
                .on_menu_event(|app_handle, event| match event.id().as_ref() {
                    "show" => {
                        if let Some(win) = app_handle.get_webview_window("main") {
                            let _ = win.show();
                            let _ = win.unminimize();
                            let _ = win.set_focus();
                        }
                    }
                    "hibernate_all" => {
                        tauri::async_runtime::spawn(async move {
                            let _ = hibernate_all_identities().await;
                        });
                    }
                    "stop_all" => {
                        tauri::async_runtime::spawn(async move {
                            let _ = stop_all_identities().await;
                        });
                    }
                    "quit" => app_handle.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        if let Some(win) = tray.app_handle().get_webview_window("main") {
                            let _ = win.show();
                            let _ = win.unminimize();
                            let _ = win.set_focus();
                        }
                    }
                });
            if let Some(icon) = app.default_window_icon().cloned() {
                builder = builder.icon(icon);
            }
            let _ = builder.build(app);
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let close_to_tray = load_manager_prefs_raw(&project_root())["close_to_tray"]
                    .as_bool()
                    .unwrap_or(false);
                if close_to_tray {
                    api.prevent_close();
                    let _ = window.hide();
                    trim_working_set();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            list_identities,
            list_identities_cached,
            inactive_caches,
            update_startup,
            open_profile_dir,
            environment_check,
            runtime_status,
            font_overview,
            download_settings,
            save_download_settings,
            test_download_proxy,
            import_runtime_archive,
            open_runtime_downloads_dir,
            cancel_runtime,
            install_runtime,
            select_python,
            setup_local_python,
            prepare_runtime,
            pick_python_path,
            pick_dialog,
            reveal_path,
            open_path,
            create_identity,
            edit_identity,
            reorder_identities,
            clone_identity,
            export_cookies,
            import_cookies,
            rebuild_identity,
            delete_identity,
            recovery_list,
            recovery_restore,
            recovery_purge,
            launch_identity,
            stop_identity,
            stop_all_identities,
            hibernate_identity,
            hibernate_all_identities,
            runtime_prefs,
            manager_prefs,
            save_manager_prefs,
            hide_to_tray,
            system_proxy,
            proxy_sources,
            proxy_nodes,
            proxy_import,
            proxy_rename,
            proxy_delete,
            proxy_refresh,
            proxy_set_core,
            clash_configs,
            ext_list,
            ext_search,
            ext_install,
            ext_import,
            ext_remove,
            data_overview,
            export_pack,
            import_pack,
            preview_pack,
            export_all_data,
            preview_restore,
            import_all_data,
            open_data_dir,
            launch_history,
            check_update,
            download_update,
            update_status,
            cancel_update,
            install_update,
            list_downloads,
            clear_downloads,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn launcher_listing_preserves_paths_with_spaces() {
        let listing = " -V:3.14[-64] *   C:\\Program Files\\Python314\\python.exe\n -V:3.13[-64]     C:\\Python313\\python.exe\n";
        assert_eq!(
            launcher_paths(listing),
            vec![
                PathBuf::from("C:\\Program Files\\Python314\\python.exe"),
                PathBuf::from("C:\\Python313\\python.exe"),
            ]
        );
    }

    #[test]
    fn registry_listing_reads_executable_and_default_install_path() {
        let output = "
HKEY_CURRENT_USER\\SOFTWARE\\Python\\PythonCore\\3.14
    ManagedByPyManager    REG_DWORD    0x1
HKEY_CURRENT_USER\\SOFTWARE\\Python\\PythonCore\\3.14\\Help
    (Default)    REG_SZ    C:\\not-an-interpreter.exe
HKEY_CURRENT_USER\\SOFTWARE\\Python\\PythonCore\\3.14\\InstallPath
    (Default)    REG_SZ    C:\\Users\\kango\\AppData\\Local\\Python\\pythoncore-3.14-64
    ExecutablePath    REG_SZ    C:\\Users\\kango\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe
HKEY_CURRENT_USER\\SOFTWARE\\Python\\PythonCore\\3.13\\InstallPath
    (Default)    REG_SZ    C:\\Python313
";
        assert_eq!(
            registry_paths(output),
            vec![
                PathBuf::from("C:\\Users\\kango\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe"),
                PathBuf::from("C:\\Users\\kango\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe"),
                PathBuf::from("C:\\Python313\\python.exe"),
            ]
        );
    }

    #[test]
    fn windows_store_stub_is_filtered() {
        assert!(is_windows_store_stub(&PathBuf::from(
            "C:\\Users\\alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe"
        )));
        assert!(!is_windows_store_stub(&PathBuf::from(
            "C:\\Users\\alice\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"
        )));
    }

    #[test]
    fn cli_error_unwraps_json_payload_without_double_wrapping() {
        assert_eq!(
            extract_cli_error(r#"{"error": "环境正在运行中，请先停止后再导出"}"#, ""),
            "环境正在运行中，请先停止后再导出"
        );
        assert_eq!(
            extract_cli_error("", "ValueError: could not draw a coherent identity"),
            "暂时没有生成符合条件的指纹，请稍后重试"
        );
    }

    #[test]
    fn extension_edits_distinguish_omitted_and_empty_lists() {
        let mut args = Vec::new();
        push_extension_selection(&serde_json::json!({}), &mut args).unwrap();
        assert!(args.is_empty());
        push_extension_selection(&serde_json::json!({"disabled_extensions": ["alpha", "beta"]}), &mut args).unwrap();
        push_extension_selection(&serde_json::json!({"disabled_extensions": []}), &mut args).unwrap();
        assert_eq!(args, vec!["--disabled-extensions=alpha,beta", "--disabled-extensions="]);
        assert!(push_extension_selection(&serde_json::json!({"disabled_extensions": 1}), &mut args).is_err());
    }

    #[test]
    fn committed_writes_are_not_terminated_by_a_probe_timeout() {
        for name in ["import-all", "rebuild", "launch", "stop", "ext-install", "proxy-refresh"] {
            assert!(!allow_hard_timeout(&[name]));
        }
        assert!(allow_hard_timeout(&["list"]));
        assert!(allow_hard_timeout(&["preview-restore"]));
    }

    #[test]
    fn update_guard_includes_orphaned_and_unreadable_runtime_records() {
        let dir = std::env::temp_dir().join(format!("cacer-idle-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        std::fs::create_dir(&dir).unwrap();
        let profiles = dir.join("profiles");
        assert!(install_guard::check_idle_profiles(&profiles).is_ok());
        let profile = profiles.join("demo");
        std::fs::create_dir_all(&profile).unwrap();
        assert!(install_guard::check_idle_profiles(&profiles).is_ok());
        std::fs::write(profile.join("runtime.json"), b"incomplete").unwrap();
        assert!(install_guard::check_idle_profiles(&profiles).is_err());
        std::fs::remove_file(profile.join("runtime.json")).unwrap();
        assert!(install_guard::check_idle_profiles(&profiles).is_ok());
        let guard = install_guard::lock_when_idle(&dir).unwrap();
        assert!(install_guard::lock_when_idle(&dir).is_err());
        drop(guard);
        #[cfg(windows)]
        {
            let folder = profile.join("profile");
            std::fs::create_dir(&folder).unwrap();
            let busy = std::fs::File::create(folder.join("parent.lock")).unwrap();
            assert!(install_guard::lock_when_idle(&dir).is_err());
            drop(busy);
        }
        assert!(install_guard::lock_when_idle(&dir).is_ok());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn list_identities_cached_reads_and_sorts_profiles() {
        let base = std::env::temp_dir().join(format!("cacer-id-cache-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let p1 = base.join("id_b");
        let p2 = base.join("id_a");
        std::fs::create_dir_all(&p1).unwrap();
        std::fs::create_dir_all(&p2).unwrap();
        std::fs::write(
            p1.join("identity.json"),
            r#"{"id":"id_b","name":"Second","sort_order":2,"created_at":"2026-12-01","engine":{"os":"macos"},"geo":{"country":"JP","locale":"ja-JP","timezone":"Asia/Tokyo","languages":["ja-JP"]},"launcher":{"ui_locale":"zh-CN","memory_cache":true},"network":{"mode":"proxy","proxy_node":"JP-1"}}"#,
        ).unwrap();
        std::fs::write(
            p2.join("identity.json"),
            r#"{"id":"id_a","name":"First","sort_order":1,"created_at":"2026-12-02","engine":{"os":"windows"},"geo":{"country":"US","locale":"en-US","timezone":"America/New_York","languages":["en-US"]},"launcher":{"ui_locale":"","memory_cache":false},"network":{"mode":"direct"}}"#,
        ).unwrap();
        let list = list_identities_cached_from_dir(&base);
        assert_eq!(list.len(), 2);
        assert_eq!(list[0]["id"], "id_a");
        assert_eq!(list[0]["os"], "windows");
        assert_eq!(list[0]["memory_cache"], false);
        assert_eq!(list[1]["id"], "id_b");
        assert_eq!(list[1]["network_mode"], "proxy");
        assert_eq!(list[1]["proxy_node"], "JP-1");
        std::fs::write(p1.join("identity.json"), r#"{"id":"id_a"}"#).unwrap();
        std::fs::write(p2.join("identity.json"),
            r#"{"id":"id_a","geo":{"languages":[{},"en"]},"network":{"proxy_node":{"a":1}},"disabled_extensions":[{}]}"#).unwrap();
        let list = list_identities_cached_from_dir(&base);
        assert_eq!(list.len(), 1);
        assert!(list[0]["proxy_node"].is_null());
        assert_eq!(list[0]["languages"], serde_json::json!(["en"]));
        assert_eq!(list[0]["disabled_extensions"], serde_json::json!([]));
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn list_downloads_reads_and_marks_file_existence() {
        let base = std::env::temp_dir().join(format!("cacer-dl-cache-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).unwrap();
        let real_file = base.join("sample.txt");
        std::fs::write(&real_file, "ok").unwrap();
        let payload = serde_json::json!([
            {"id": "1", "filename": "sample.txt", "path": real_file.to_string_lossy()},
            {"id": "2", "filename": "gone.txt", "path": base.join("gone.txt").to_string_lossy()}
        ]);
        std::fs::write(base.join("downloads.json"), payload.to_string()).unwrap();
        let list = downloads::list(&base).unwrap();
        assert_eq!(list.len(), 2);
        assert_eq!(list[0]["exists"], true);
        assert_eq!(list[1]["exists"], false);
        let _ = std::fs::remove_dir_all(&base);
    }
}

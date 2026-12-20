//! Download fixed, build-verified runtimes without requiring Python to exist.
use crate::task::{MIRRORS, TaskControl, TaskStatus};
#[cfg(test)]
use crate::task::windows_proxy;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Clone, Deserialize)]
pub struct Asset {
    pub sha256: String,
    pub size: u64,
    pub unpacked_size: u64,
    pub url: String,
}
#[derive(Clone, Deserialize)]
pub struct Manifest {
    pub schema: u32,
    pub engine_id: String,
    pub python_version: String,
    pub python: Asset,
    pub fonts: Option<Asset>,
    #[serde(default)]
    pub font_packs: Vec<FontPack>,
    #[serde(default)]
    pub font_index: serde_json::Value,
}
#[derive(Clone, Deserialize)]
pub struct FontPack {
    pub id: String,
    pub name: String,
    pub count: u64,
    #[serde(flatten)]
    pub asset: Asset,
}
pub type Status = TaskStatus;
static TASK: TaskControl = TaskControl::new();

pub fn status() -> Status { TASK.status() }
pub fn cancel() { TASK.cancel(); }
pub(crate) fn cancelled() -> Result<(), String> { TASK.cancelled("已取消，可重新尝试") }
pub(crate) fn progress(message: &str, downloaded: u64, total: u64) {
    TASK.progress(message, downloaded, total);
}
pub fn operation<T>(work: impl FnOnce() -> Result<T, String>) -> Result<T, String> {
    TASK.run("另一个运行时安装正在进行", "正在准备", 0, "准备完成", work)
}
pub fn resource_dir(root: &Path) -> PathBuf {
    let packaged = root.join("resources/runtime");
    if packaged.join("manifest.json").is_file() { packaged } else { root.join("runtime") }
}
pub fn manifest(root: &Path) -> Result<Manifest, String> {
    let bytes = fs::read(resource_dir(root).join("manifest.json"))
        .map_err(|_| "当前构建没有运行时清单，请使用正式安装包".to_string())?;
    let manifest: Manifest = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
    if !matches!(manifest.schema, 1 | 2) || !valid_hash(&manifest.engine_id)
        || !valid_hash(&manifest.python.sha256)
        || (manifest.schema == 1 && manifest.fonts.as_ref().is_none_or(|a| !valid_hash(&a.sha256)))
        || (manifest.schema == 2 && (manifest.font_packs.is_empty()
            || !manifest.font_packs.iter().any(|p| p.id == "base")
            || manifest.font_packs.iter().any(|p| !valid_hash(&p.asset.sha256)
                || p.id.is_empty() || !p.id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')))) {
        return Err("运行时清单无效".into());
    }
    Ok(manifest)
}
fn valid_hash(hash: &str) -> bool {
    hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit())
}
pub fn cache(root: &Path) -> PathBuf {
    super::storage_root(root).parent().unwrap_or(root).join("runtime-cache")
}
/// Read-only. A different install may still need an otherwise inactive cache.
/// Sizes are logical file lengths, not a promise of recoverable disk space.
pub fn inactive_caches(root: &Path) -> Result<Vec<serde_json::Value>, String> {
    let manifest = manifest(root)?;
    let cache_dir = cache(root);
    let active_engine = engine_dir(root, &manifest);
    let active_python = python_dir(root, &manifest);
    let selected = selected_python(root);
    let mut items = vec![];
    if !cache_dir.try_exists().map_err(|e| e.to_string())? {
        return Ok(items);
    }
    for entry in fs::read_dir(&cache_dir).map_err(|e| e.to_string())? {
        let path = entry.map_err(|e| e.to_string())?.path();
        if path == active_engine || path == active_python ||
            selected.as_ref().is_some_and(|sel| sel.starts_with(&path)) {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else { continue; };
        if !(name.starts_with("engine-") || name.starts_with("python-") || name.starts_with("local-venv-"))
            || path.is_symlink() || !path.is_dir() {
            continue;
        }
        let Ok(marker) = fs::read_to_string(path.join(".complete")) else { continue; };
        if !valid_hash(&marker) || !name.contains(&marker[..16]) { continue; }
        items.push(serde_json::json!({
            "name": name,
            "size": logical_size(&path).ok(),
            "path": path,
        }));
    }
    items.sort_by_key(|row| row["name"].to_string());
    Ok(items)
}

fn logical_size(root: &Path) -> std::io::Result<u64> {
    let mut size = 0_u64;
    let mut dirs = vec![root.to_path_buf()];
    while let Some(dir) = dirs.pop() {
        let meta = dir.symlink_metadata()?;
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            if meta.file_attributes() & 0x400 != 0 { continue; } // reparse point / junction
        }
        if meta.is_symlink() { continue; }
        if meta.is_dir() {
            for entry in fs::read_dir(dir)? { dirs.push(entry?.path()); }
        } else if meta.is_file() {
            size = size.saturating_add(meta.len());
        }
    }
    Ok(size)
}
pub fn python_dir(root: &Path, manifest: &Manifest) -> PathBuf {
    cache(root).join(format!("python-{}", &manifest.python.sha256[..16]))
}
pub fn engine_dir(root: &Path, manifest: &Manifest) -> PathBuf {
    if let Some(fonts) = &manifest.fonts {
        cache(root).join(format!("engine-{}-{}", &manifest.engine_id[..16], &fonts.sha256[..16]))
    } else {
        let mut digest = Sha256::new();
        for pack in &manifest.font_packs { digest.update(pack.asset.sha256.as_bytes()); }
        cache(root).join(format!("engine-{}-{:x}", &manifest.engine_id[..16], digest.finalize()))
    }
}
pub(crate) fn complete(directory: &Path, hash: &str) -> bool {
    fs::read_to_string(directory.join(".complete")).map(|s| s == hash).unwrap_or(false)
}
pub fn prepared_engine(root: &Path) -> Option<PathBuf> {
    let manifest = manifest(root).ok()?;
    let directory = engine_dir(root, &manifest);
    (complete(&directory, manifest.fonts.as_ref().map(|a| a.sha256.as_str()).unwrap_or(&manifest.engine_id))
        && directory.join("camoufox.exe").is_file())
        .then_some(directory)
}
pub fn prepared_python(root: &Path) -> Option<PathBuf> {
    let manifest = manifest(root).ok()?;
    let directory = python_dir(root, &manifest);
    let executable = directory.join("python.exe");
    (complete(&directory, &manifest.python.sha256) && executable.is_file()).then_some(executable)
}
pub fn selected_python(root: &Path) -> Option<PathBuf> {
    let path = PathBuf::from(fs::read_to_string(cache(root).join("python-path.txt")).ok()?.trim());
    path.is_file().then_some(path)
}
fn write_preference(root: &Path, name: &str, bytes: &[u8]) -> Result<(), String> {
    let dir = cache(root);
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map_err(|e| e.to_string())?.as_nanos();
    let temp = dir.join(format!(".{name}-{}-{nonce}.tmp", std::process::id()));
    let mut staged = File::create_new(&temp).map_err(|e| e.to_string())?;
    let result = (|| -> std::io::Result<()> {
        staged.write_all(bytes)?;
        staged.sync_all()?;
        drop(staged);
        fs::rename(&temp, dir.join(name))
    })();
    if let Err(err) = result {
        let _ = fs::remove_file(temp);
        return Err(format!("无法保存 {name}，原设置已保留。{err}"));
    }
    Ok(())
}
pub fn save_selected_python(root: &Path, executable: &Path) -> Result<(), String> {
    write_preference(root, "python-path.txt", executable.to_string_lossy().as_bytes())?;
    super::reset_python_cache();
    Ok(())
}
/// Accept either a `python.exe` file path or a Python installation / venv directory.
pub fn resolve_python_input(input: &str) -> Result<PathBuf, String> {
    let trimmed = input.trim().trim_matches('"');
    if trimmed.is_empty() {
        return Err("请选择 Python 目录或 python.exe 文件".into());
    }
    let path = PathBuf::from(trimmed);
    if path.is_file() {
        return Ok(path);
    }
    if path.is_dir() {
        let candidates = [
            path.join("python.exe"),
            path.join("Scripts").join("python.exe"),
            path.join(".venv").join("Scripts").join("python.exe"),
            path.join("venv").join("Scripts").join("python.exe"),
            path.join("bin").join("python.exe"),
        ];
        if let Some(found) = candidates.into_iter().find(|candidate| candidate.is_file()) {
            return Ok(found);
        }
        return Err("该目录中未找到 python.exe，请选择 Python 安装目录或 python.exe 文件".into());
    }
    Err("路径不存在，请选择有效的 Python 目录或 python.exe 文件".into())
}
const DEP_CHECK_SCRIPT: &str = r#"import importlib
missing = []
for mod in ("camoufox", "playwright", "fpgen", "PIL", "socks", "yaml"):
    try:
        importlib.import_module(mod)
    except Exception:
        missing.append(mod)
if missing:
    print(", ".join(missing))
    raise SystemExit(1)
"#;
/// Verify that all required runtime modules can be imported. Returns `Err(missing)`
/// listing the missing module names or failure reason.
pub fn missing_dependencies(python: &Path, cwd: &Path, timeout: Duration) -> Result<(), String> {
    match super::run_output_with_timeout(python, &["-c", DEP_CHECK_SCRIPT], cwd, timeout) {
        Some((true, _, _)) => Ok(()),
        Some((false, stdout, stderr)) => {
            let detail = stdout.trim();
            if !detail.is_empty() {
                Err(detail.to_string())
            } else {
                let err = stderr.lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("依赖检查失败");
                Err(err.trim().to_string())
            }
        }
        None => Err("依赖检查超时".into()),
    }
}
pub fn python_minor_version(python: &Path) -> Result<(u32, u32, String), String> {
    let script = "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}|{sys.version.split()[0]}')";
    let cwd = python.parent().unwrap_or_else(|| Path::new("."));
    let Some((true, stdout, _)) = super::run_output_with_timeout(python, &["-c", script], cwd, Duration::from_secs(10)) else {
        return Err("无法执行该 Python 解释器，请确认选择了有效的 python.exe".into());
    };
    let line = stdout.trim();
    let Some((mm, full)) = line.split_once('|') else {
        return Err("无法识别该 Python 版本".into());
    };
    let mut parts = mm.split('.');
    let major = parts.next().and_then(|v| v.parse::<u32>().ok()).ok_or("无法解析 Python 主版本号")?;
    let minor = parts.next().and_then(|v| v.parse::<u32>().ok()).ok_or("无法解析 Python 次版本号")?;
    Ok((major, minor, full.to_string()))
}
pub fn select_python(root: &Path, path: &str) -> Result<PathBuf, String> {
    let executable = resolve_python_input(path)?;
    if let Err(missing) = missing_dependencies(&executable, &super::code_root(root), Duration::from_secs(20)) {
        return Err(format!("该 Python 缺少运行依赖（{missing}），请点「一键安装依赖」复用此 Python 自动配置"));
    }
    save_selected_python(root, &executable)?;
    Ok(executable)
}
const DIRECT_RUNTIME_PACKAGES: [&str; 6] = [
    "camoufox[geoip]",
    "playwright",
    "fpgen",
    "Pillow",
    "PySocks",
    "PyYAML",
];
const PYPI_MIRRORS: [(&str, &str, &str); 2] = [
    ("https://pypi.tuna.tsinghua.edu.cn/simple", "", "清华镜像"),
    ("https://mirrors.aliyun.com/pypi/simple/", "", "阿里云镜像"),
];
fn run_cancellable_command(
    program: &Path,
    args: &[String],
    cwd: &Path,
    timeout: Duration,
    label: &str,
) -> Result<(), String> {
    use std::io::{BufRead, BufReader};
    use std::process::Stdio;
    cancelled()?;
    let mut child = super::silent_command(program)
        .args(args)
        .current_dir(cwd)
        .env("PYTHONIOENCODING", "utf-8")
        .env("PIP_DISABLE_PIP_VERSION_CHECK", "1")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("无法启动进程：{e}"))?;
    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let label_owned = label.to_string();
    let stdout_thread = std::thread::spawn(move || {
        let mut last = String::new();
        if let Some(pipe) = stdout_pipe {
            for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                let text = line.trim();
                if text.is_empty() { continue; }
                last = text.to_string();
                if text.starts_with("Collecting ")
                    || text.starts_with("Downloading ")
                    || text.starts_with("Installing collected")
                    || text.starts_with("Using cached ")
                {
                    let summary: String = text.chars().take(64).collect();
                    progress(&format!("{label_owned} · {summary}"), 0, 0);
                }
            }
        }
        last
    });
    let stderr_thread = std::thread::spawn(move || {
        let mut lines = Vec::new();
        if let Some(pipe) = stderr_pipe {
            for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                let text = line.trim();
                if !text.is_empty() {
                    lines.push(text.to_string());
                    if lines.len() > 20 { lines.remove(0); }
                }
            }
        }
        lines.join("\n")
    });
    let started = std::time::Instant::now();
    let status = loop {
        if TASK.is_cancelled() {
            let _ = child.kill();
            let _ = child.wait();
            return Err("已取消，可重新尝试".into());
        }
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() < timeout => {
                std::thread::sleep(Duration::from_millis(150));
            }
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("执行超时，请检查网络连接".into());
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("等待进程失败：{e}"));
            }
        }
    };
    let last_stdout = stdout_thread.join().unwrap_or_default();
    let stderr_text = stderr_thread.join().unwrap_or_default();
    if status.success() {
        Ok(())
    } else {
        let detail = stderr_text
            .lines()
            .rev()
            .find(|line| !line.trim().is_empty())
            .map(str::to_string)
            .filter(|s| !s.is_empty())
            .unwrap_or(last_stdout);
        Err(if detail.is_empty() { format!("退出码 {}", status.code().unwrap_or(-1)) } else { detail })
    }
}
fn is_resolution_error(error: &str) -> bool {
    let lower = error.to_ascii_lowercase();
    lower.contains("no matching distribution")
        || lower.contains("could not find a version")
        || lower.contains("requires-python")
        || lower.contains("ignored the following versions")
}
/// Reuse an existing local Python: if it already has all dependencies, select it directly;
/// otherwise create an isolated venv under `runtime-cache` from that Python and install
/// dependencies via pip (avoiding downloading the full standalone Python archive).
pub fn setup_local_python(root: &Path, input_path: Option<&str>, proxy: &str) -> Result<PathBuf, String> {
    let base_python = match input_path.map(str::trim).filter(|s| !s.is_empty()) {
        Some(text) => resolve_python_input(text)?,
        None => super::best_local_python(root)
            .ok_or("未自动检测到本机 Python，请先选择本地 Python 目录或手动安装")?,
    };
    let code = super::code_root(root);
    progress("正在检查本机 Python 版本…", 0, 0);
    let (major, minor, full_version) = python_minor_version(&base_python)?;
    if major != 3 || minor < 10 {
        return Err(format!("该 Python 版本过低（{full_version}），需要 Python 3.10 及以上版本"));
    }
    progress(&format!("正在检查 Python {full_version} 已有依赖…"), 0, 0);
    if missing_dependencies(&base_python, &code, Duration::from_secs(20)).is_ok() {
        save_selected_python(root, &base_python)?;
        return Ok(base_python);
    }
    let venv_key = format!(
        "{:x}",
        Sha256::digest(format!("{}|{}", base_python.to_string_lossy().to_ascii_lowercase(), full_version).as_bytes())
    );
    let venv_id = &venv_key[..16];
    let venv_dir = cache(root).join(format!("local-venv-{venv_id}"));
    let venv_python = venv_dir.join("Scripts").join("python.exe");
    if complete(&venv_dir, &venv_key)
        && venv_python.is_file()
        && missing_dependencies(&venv_python, &code, Duration::from_secs(20)).is_ok()
    {
        save_selected_python(root, &venv_python)?;
        return Ok(venv_python);
    }
    cancelled()?;
    progress(&format!("正在基于本机 Python {full_version} 创建独立环境…"), 0, 0);
    fs::create_dir_all(cache(root)).map_err(|e| e.to_string())?;
    if venv_dir.exists() {
        let _ = fs::remove_dir_all(&venv_dir);
    }
    let venv_result = (|| -> Result<PathBuf, String> {
        run_cancellable_command(
            &base_python,
            &["-m".into(), "venv".into(), venv_dir.to_string_lossy().into_owned()],
            &code,
            Duration::from_secs(120),
            "正在创建虚拟环境",
        ).map_err(|e| format!("基于本机 Python 创建独立环境失败：{e}"))?;
        if !venv_python.is_file() {
            return Err("虚拟环境创建不完整（未找到 Scripts\\python.exe）".into());
        }
        if !super::run_with_timeout(&venv_python, &["-m", "pip", "--version"], &venv_dir, Duration::from_secs(20)).unwrap_or(false) {
            progress("正在初始化 pip…", 0, 0);
            run_cancellable_command(
                &venv_python,
                &["-m".into(), "ensurepip".into(), "--upgrade".into()],
                &venv_dir,
                Duration::from_secs(120),
                "正在初始化 pip",
            ).map_err(|e| format!("初始化 pip 失败：{e}"))?;
        }
        let settings = download_settings(root)?;
        let explicit_proxy = if proxy.trim().is_empty() { settings.proxy } else { proxy.to_string() };
        let system = crate::task::system_proxy_url();
        let mut routes: Vec<(Option<&str>, Option<&str>, String, String)> = Vec::new();
        if !explicit_proxy.trim().is_empty() {
            routes.push((None, None, explicit_proxy.trim().to_string(), "指定代理".into()));
        }
        for (url, host, label) in PYPI_MIRRORS {
            routes.push((Some(url), Some(host), String::new(), label.into()));
        }
        if let Some(sys_proxy) = system {
            routes.push((None, None, sys_proxy, "系统代理".into()));
        }
        routes.push((None, None, String::new(), "官方源".into()));

        let requirements_file = resource_dir(root).join("requirements.txt");
        let use_locked = requirements_file.is_file()
            && manifest(root).ok().is_some_and(|m| m.python_version == format!("{major}.{minor}"));
        let mut plans: Vec<Vec<String>> = Vec::new();
        if use_locked {
            plans.push(vec!["-r".into(), requirements_file.to_string_lossy().into_owned()]);
        }
        plans.push(DIRECT_RUNTIME_PACKAGES.iter().map(|s| (*s).to_string()).collect());

        let mut installed = false;
        let mut last_error = String::new();
        'plans: for plan in plans {
            for (index_url, trusted_host, route_proxy, route_label) in &routes {
                cancelled()?;
                let label = format!("正在安装依赖 · {route_label}");
                progress(&label, 0, 0);
                let mut args: Vec<String> = vec![
                    "-m".into(),
                    "pip".into(),
                    "install".into(),
                    "--prefer-binary".into(),
                    "--default-timeout".into(),
                    "30".into(),
                    "--retries".into(),
                    "2".into(),
                ];
                if let Some(url) = index_url {
                    args.push("-i".into());
                    args.push((*url).into());
                }
                if let Some(host) = trusted_host.filter(|h| !h.is_empty()) {
                    args.push("--trusted-host".into());
                    args.push(host.into());
                }
                if !route_proxy.is_empty() {
                    args.push("--proxy".into());
                    args.push(route_proxy.clone());
                }
                args.extend(plan.iter().cloned());
                match run_cancellable_command(&venv_python, &args, &venv_dir, Duration::from_secs(600), &label) {
                    Ok(()) => {
                        installed = true;
                        break 'plans;
                    }
                    Err(error) => {
                        cancelled()?;
                        last_error = format!("{route_label}：{error}");
                        if plan.first().map(String::as_str) == Some("-r") && is_resolution_error(&error) {
                            break;
                        }
                    }
                }
            }
        }
        if !installed {
            return Err(format!("所有下载线路均失败，无法通过 pip 安装依赖。{last_error}"));
        }
        progress("正在验证依赖…", 0, 0);
        if let Err(missing) = missing_dependencies(&venv_python, &code, Duration::from_secs(30)) {
            return Err(format!("依赖安装后验证失败（缺少：{missing}）"));
        }
        cancelled()?;
        fs::write(venv_dir.join(".complete"), &venv_key).map_err(|e| e.to_string())?;
        save_selected_python(root, &venv_python)?;
        Ok(venv_python)
    })();
    if venv_result.is_err() {
        let _ = fs::remove_dir_all(&venv_dir);
    }
    venv_result
}
/// Open a native Windows folder, open-file, or save-file dialog directly via Win32
/// so the dialog opens immediately and always follows the Windows system UI language.
pub fn pick_dialog(
    kind: &str,
    title: Option<&str>,
    filter: Option<&str>,
    default_name: Option<&str>,
    default_dir: Option<&str>,
) -> Result<Option<String>, String> {
    crate::win_dialog::pick(kind, title, filter, default_name, default_dir)
}
pub fn pick_python_location(kind: &str) -> Result<Option<String>, String> {
    match kind {
        "dir" => pick_dialog(
            "open_dir",
            Some("选择本机 Python 安装目录（包含 python.exe 或 Scripts\\python.exe）"),
            None,
            None,
            None,
        ),
        "file" => pick_dialog(
            "open_file",
            Some("选择 python.exe"),
            Some("Python 解释器 (python.exe)|python.exe|可执行文件 (*.exe)|*.exe"),
            None,
            None,
        ),
        _ => Err("未知选择类型".into()),
    }
}
fn digest_file(path: &Path) -> Result<String, String> {
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let mut digest = Sha256::new();
    let mut buffer = [0u8; 1024 * 128];
    loop {
        cancelled()?;
        let length = file.read(&mut buffer).map_err(|e| e.to_string())?;
        if length == 0 { break; }
        digest.update(&buffer[..length]);
    }
    Ok(format!("{:x}", digest.finalize()))
}
#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct DownloadSettings {
    pub proxy: String,
    pub mirror: String,
}
pub fn download_settings(root: &Path) -> Result<DownloadSettings, String> {
    let path = cache(root).join("download-settings.json");
    let bytes = match fs::read(&path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(DownloadSettings::default()),
        Err(e) => return Err(format!("无法读取管理器下载设置，已保留原文件。{e}")),
    };
    serde_json::from_slice(&bytes)
        .map_err(|_| format!("下载设置格式异常，请先核对并备份 {}", path.display()))
}
#[derive(Deserialize)]
pub struct DownloadChange {
    pub proxy: String,
    pub mirror: Option<String>,
}
pub fn update_download_settings(root: &Path, change: DownloadChange) -> Result<(), String> {
    let dir = cache(root);
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let lock = File::options().read(true).write(true).create(true).truncate(false)
        .open(dir.join("download-settings.lock")).map_err(|e| e.to_string())?;
    lock.try_lock().map_err(|_| "其他窗口正在保存下载设置，请重试")?;
    let mut settings = download_settings(root)?;
    settings.proxy = change.proxy;
    if let Some(value) = change.mirror { settings.mirror = value; }
    save_download_settings(root, &settings)
}
pub fn save_download_settings(root: &Path, settings: &DownloadSettings) -> Result<(), String> {
    if !settings.proxy.trim().is_empty() {
        reqwest::Proxy::all(settings.proxy.trim()).map_err(|_| "下载代理格式无效")?;
    }
    if !settings.mirror.trim().is_empty() {
        let url = reqwest::Url::parse(settings.mirror.trim()).map_err(|_| "镜像地址格式无效")?;
        if url.scheme() != "https" || url.host_str().is_none() || url.query().is_some() || url.fragment().is_some() {
            return Err("镜像需为 HTTPS 前缀，不含查询参数或片段".into());
        }
    }
    write_preference(root, "download-settings.json", &serde_json::to_vec(settings).map_err(|e| e.to_string())?)
}
fn asset_filename(asset: &Asset) -> Option<String> {
    let url = reqwest::Url::parse(&asset.url).ok()?;
    let name = url.path_segments()?.next_back()?.trim();
    if name.is_empty() || name.contains(['/', '\\', ':']) || matches!(name, "." | "..") {
        return None;
    }
    Some(name.to_string())
}
/// Directory where downloaded or manually placed runtime/font ZIP archives are cached.
pub fn downloads_dir(root: &Path) -> PathBuf {
    cache(root).join("downloads")
}
/// Verify a candidate ZIP archive against the manifest size and SHA256 digest.
fn matches_asset(path: &Path, asset: &Asset) -> Result<bool, String> {
    if !path.is_file() {
        return Ok(false);
    }
    if fs::metadata(path).map_err(|e| e.to_string())?.len() != asset.size {
        return Ok(false);
    }
    Ok(digest_file(path)? == asset.sha256)
}
/// Import a manually downloaded font/python ZIP from anywhere on disk into the
/// verified downloads cache so subsequent installation works completely offline.
pub fn import_archive(root: &Path, path: &str) -> Result<serde_json::Value, String> {
    let source = PathBuf::from(path.trim().trim_matches('"'));
    if !source.is_file() {
        return Err("请选择有效的 ZIP 文件".into());
    }
    let manifest = manifest(root)?;
    let size = fs::metadata(&source).map_err(|e| e.to_string())?.len();
    progress("正在校验离线包 SHA256…", 0, size);
    let hash = digest_file(&source)?;
    let matched = if manifest.python.size == size && manifest.python.sha256 == hash {
        Some(("python".to_string(), "python".to_string(), "独立 Python 运行时".to_string(), manifest.python.clone()))
    } else if let Some(fonts) = manifest.fonts.as_ref().filter(|a| a.size == size && a.sha256 == hash) {
        Some(("fonts".to_string(), "all".to_string(), "完整浏览器字体包".to_string(), fonts.clone()))
    } else {
        manifest.font_packs.iter()
            .find(|pack| pack.asset.size == size && pack.asset.sha256 == hash)
            .map(|pack| ("font_pack".to_string(), pack.id.clone(), pack.name.clone(), pack.asset.clone()))
    };
    let Some((kind, id, name, asset)) = matched else {
        return Err("文件大小或 SHA256 与当前版本清单不匹配，请确认下载的是本版本对应的压缩包".into());
    };
    let downloads = downloads_dir(root);
    fs::create_dir_all(&downloads).map_err(|e| e.to_string())?;
    let target = downloads.join(format!("{}.zip", asset.sha256));
    if source.canonicalize().ok() != target.canonicalize().ok() {
        fs::copy(&source, &target).map_err(|e| format!("复制离线包失败：{e}"))?;
    }
    Ok(serde_json::json!({ "kind": kind, "id": id, "name": name, "path": target.display().to_string() }))
}
/// Test whether a user-supplied HTTP/SOCKS5 proxy can reach GitHub Releases.
pub fn test_proxy(proxy: &str) -> Result<serde_json::Value, String> {
    let proxy = proxy.trim();
    if proxy.is_empty() {
        return Err("请先填写代理地址".into());
    }
    let parsed_proxy = reqwest::Proxy::all(proxy).map_err(|_| "代理地址格式无效，请使用 http:// 或 socks5:// 开头".to_string())?;
    let started = std::time::Instant::now();
    let result: Result<u16, String> = tauri::async_runtime::block_on(async {
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(8))
            .timeout(Duration::from_secs(12))
            .user_agent("Cacer-proxy-check")
            .proxy(parsed_proxy)
            .build()
            .map_err(|e| format!("初始化代理失败：{e}"))?;
        let response = client
            .head("https://github.com/baseless1119/CacerBrowser/releases")
            .send()
            .await
            .map_err(|e| {
                let text = e.to_string();
                if text.to_ascii_lowercase().contains("timed out") {
                    "连接超时，请确认代理已开启且能访问 GitHub".to_string()
                } else if text.contains("10061") || text.to_ascii_lowercase().contains("refused") {
                    "无法连接到该代理端口（连接被拒绝），请检查端口号".to_string()
                } else {
                    format!("代理不可用：{text}")
                }
            })?;
        let code = response.status().as_u16();
        if code >= 500 {
            return Err(format!("代理返回服务端错误（HTTP {code}）"));
        }
        Ok(code)
    });
    let status = result?;
    Ok(serde_json::json!({
        "ok": true,
        "status": status,
        "latency_ms": started.elapsed().as_millis() as u64,
    }))
}
pub(crate) fn download(root: &Path, asset: &Asset, proxy: &str, name: &str) -> Result<PathBuf, String> {
    let parsed = reqwest::Url::parse(&asset.url).map_err(|e| e.to_string())?;
    if parsed.scheme() != "https" || parsed.host_str() != Some("github.com")
        || !parsed.path().starts_with("/baseless1119/CacerBrowser/releases/download/") {
        return Err("运行时下载地址不属于项目 Release".into());
    }
    // Check local cache first (both <sha256>.zip and manually placed original filename).
    let downloads = downloads_dir(root);
    let hashed = downloads.join(format!("{}.zip", asset.sha256));
    if matches_asset(&hashed, asset)? {
        return Ok(hashed);
    }
    if let Some(filename) = asset_filename(asset) {
        let manual = downloads.join(filename);
        if matches_asset(&manual, asset)? {
            return Ok(manual);
        }
    }
    let settings = download_settings(root)?;
    let proxy = if proxy.trim().is_empty() { settings.proxy } else { proxy.to_string() };
    let system = crate::task::system_proxy_url();
    let mut routes: Vec<crate::downloader::Route> = Vec::new();
    if !proxy.trim().is_empty() {
        routes.push(crate::downloader::Route {
            url: asset.url.clone(),
            proxy: proxy.clone(),
            direct: false,
            label: "指定代理".into(),
            key: format!("proxy:{proxy}"),
            is_origin: true,
            explicit_proxy: true,
        });
    }
    if let Some(system) = system {
        routes.push(crate::downloader::Route {
            url: asset.url.clone(),
            proxy: system.clone(),
            direct: false,
            label: "系统代理".into(),
            key: format!("sysproxy:{system}"),
            is_origin: true,
            explicit_proxy: false,
        });
    }
    let custom_mirror = settings.mirror.trim().trim_end_matches('/');
    if !custom_mirror.is_empty() {
        let host = custom_mirror.trim_start_matches("https://");
        routes.push(crate::downloader::Route {
            url: format!("{custom_mirror}/{}", asset.url),
            proxy: String::new(),
            direct: true,
            label: format!("自定义镜像 {host}"),
            key: format!("custom-mirror:{custom_mirror}"),
            is_origin: false,
            explicit_proxy: false,
        });
    }
    for mirror in MIRRORS {
        let host = mirror.trim_start_matches("https://");
        routes.push(crate::downloader::Route {
            url: format!("{mirror}/{}", asset.url),
            proxy: String::new(),
            direct: true,
            label: format!("镜像 {host}"),
            key: format!("mirror:{host}"),
            is_origin: false,
            explicit_proxy: false,
        });
    }
    routes.push(crate::downloader::Route {
        url: asset.url.clone(),
        proxy: String::new(),
        direct: false,
        label: "环境代理".into(),
        key: "env-proxy".into(),
        is_origin: true,
        explicit_proxy: false,
    });
    routes.push(crate::downloader::Route {
        url: asset.url.clone(),
        proxy: String::new(),
        direct: true,
        label: "GitHub 直连".into(),
        key: "direct".into(),
        is_origin: true,
        explicit_proxy: false,
    });
    let spec = crate::downloader::FetchSpec {
        target: &hashed,
        expected_size: asset.size,
        expected_sha256: &asset.sha256,
        require_mz_magic: false,
        label: name,
        user_agent: "Cacer-runtime",
        cancel_msg: "已取消，可重新尝试",
        origin_url: &asset.url,
    };
    crate::downloader::fetch(&TASK, &spec, routes)
}
#[cfg(test)]
fn download_attempt(root: &Path, asset: &Asset, request_url: &str, proxy: &str, direct: bool, name: &str) -> Result<PathBuf, String> {
    let url = reqwest::Url::parse(&asset.url).map_err(|e| e.to_string())?;
    if url.scheme() != "https" || url.host_str() != Some("github.com")
        || !url.path().starts_with("/baseless1119/CacerBrowser/releases/download/") {
        return Err("运行时下载地址不属于项目 Release".into());
    }
    let downloads = downloads_dir(root);
    fs::create_dir_all(&downloads).map_err(|e| e.to_string())?;
    let target = downloads.join(format!("{}.zip", asset.sha256));
    if matches_asset(&target, asset)? {
        return Ok(target);
    }
    let route = crate::downloader::Route {
        url: request_url.to_string(),
        proxy: proxy.to_string(),
        direct,
        label: name.to_string(),
        key: format!("test:{request_url}"),
        is_origin: request_url == asset.url,
        explicit_proxy: !proxy.trim().is_empty(),
    };
    let spec = crate::downloader::FetchSpec {
        target: &target,
        expected_size: asset.size,
        expected_sha256: &asset.sha256,
        require_mz_magic: false,
        label: name,
        user_agent: "Cacer-runtime",
        cancel_msg: "已取消，可重新尝试",
        origin_url: &asset.url,
    };
    crate::downloader::fetch(&TASK, &spec, vec![route])
}
pub(crate) fn extract(archive: &Path, target: &Path, limit: u64) -> Result<(), String> {
    let mut archive = zip::ZipArchive::new(File::open(archive).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    let mut total = 0u64;
    for index in 0..archive.len() {
        cancelled()?;
        let mut entry = archive.by_index(index).map_err(|e| e.to_string())?;
        let relative = entry.enclosed_name().ok_or("压缩包包含非法路径")?;
        // Windows also interprets backslashes, drive letters and ADS separators.
        if relative.components().any(|part| !matches!(part, std::path::Component::Normal(_)))
            || entry.name().contains(['\\', ':'])
            || entry.unix_mode().map(|m| m & 0o170000 == 0o120000).unwrap_or(false) {
            return Err("压缩包包含非法路径".into());
        }
        total = total.checked_add(entry.size()).ok_or("解压大小溢出")?;
        if total > limit { return Err("解压大小超出清单".into()); }
        let output = target.join(relative);
        if entry.is_dir() { fs::create_dir_all(output).map_err(|e| e.to_string())?; continue; }
        fs::create_dir_all(output.parent().ok_or("非法路径")?).map_err(|e| e.to_string())?;
        let mut file = File::create(&output).map_err(|e| e.to_string())?;
        let mut buffer = [0u8; 128 * 1024];
        let mut written = 0u64;
        loop {
            cancelled()?;
            let length = entry.read(&mut buffer).map_err(|e| e.to_string())?;
            if length == 0 { break; }
            written += length as u64;
            if written > entry.size() { return Err("文件解压大小无效".into()); }
            file.write_all(&buffer[..length]).map_err(|e| e.to_string())?;
        }
    }
    if total != limit { return Err("解压内容不完整".into()); }
    Ok(())
}
pub(crate) fn copy_tree(source: &Path, target: &Path) -> Result<(), String> {
    fs::create_dir_all(target).map_err(|e| e.to_string())?;
    for entry in fs::read_dir(source).map_err(|e| e.to_string())? {
        cancelled()?;
        let entry = entry.map_err(|e| e.to_string())?;
        if entry.file_type().map_err(|e| e.to_string())?.is_dir() {
            copy_tree(&entry.path(), &target.join(entry.file_name()))?;
        } else {
            fs::copy(entry.path(), target.join(entry.file_name())).map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}
pub fn install(root: &Path, kind: &str, proxy: &str) -> Result<PathBuf, String> {
    let manifest = manifest(root)?;
    let (asset, target, label) = match kind {
        "python" => (&manifest.python, python_dir(root, &manifest), "正在下载 Python 与依赖"),
        "fonts" => (manifest.fonts.as_ref().ok_or("请选择语言字体包")?, engine_dir(root, &manifest), "正在下载浏览器字体"),
        _ => return Err("未知运行时类型".into()),
    };
    if complete(&target, &asset.sha256)
        && ((kind == "python" && target.join("python.exe").is_file())
            || (kind == "fonts" && target.join("camoufox.exe").is_file()))
    {
        return Ok(target);
    }
    let archive = download(root, asset, proxy, label)?;
    progress("正在解压并验证", asset.size, asset.size);
    let staging = target.with_extension("staging");
    if staging.exists() { fs::remove_dir_all(&staging).map_err(|e| e.to_string())?; }
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;
    let result = (|| {
        if kind == "fonts" {
            copy_tree(&resource_dir(root).join("camoufox"), &staging)?;
            extract(&archive, &staging.join("fonts"), asset.unpacked_size)?;
        } else {
            extract(&archive, &staging, asset.unpacked_size)?;
            if !super::run_with_timeout(&staging.join("python.exe"), &["-c", "import camoufox, playwright, fpgen, PIL, socks, yaml"], &staging, Duration::from_secs(30)).unwrap_or(false) {
                return Err("Python 依赖验证失败".into());
            }
        }
        cancelled()?;
        fs::write(staging.join(".complete"), &asset.sha256).map_err(|e| e.to_string())?;
        let old = target.with_extension("old");
        if old.exists() { let _ = fs::remove_dir_all(&old); }
        let moved_old = if target.exists() {
            fs::rename(&target, &old).map_err(|e| e.to_string())?;
            true
        } else {
            false
        };
        if let Err(err) = fs::rename(&staging, &target) {
            if moved_old { let _ = fs::rename(&old, &target); }
            return Err(err.to_string());
        }
        if moved_old { let _ = fs::remove_dir_all(&old); }
        let _ = fs::remove_file(&archive);
        Ok(target)
    })();
    if result.is_err() { let _ = fs::remove_dir_all(staging); }
    result
}
fn ps_quote(text: &str) -> String { format!("'{}'", text.replace('\'', "''")) }
pub fn guide(root: &Path) -> Result<String, String> {
    let manifest = manifest(root).ok();
    let version = manifest.as_ref().map(|m| m.python_version.as_str()).unwrap_or("3.12");
    let suffix = manifest.as_ref().map(|m| &m.python.sha256[..16]).unwrap_or("local");
    let destination = cache(root).join(format!("manual-python-{suffix}"));
    let requirements = resource_dir(root).join("requirements.txt");
    let install_cmd = if requirements.is_file() {
        format!("& {} -m pip install -r {}", ps_quote(&destination.join("Scripts/python.exe").to_string_lossy()), ps_quote(&requirements.to_string_lossy()))
    } else {
        format!("& {} -m pip install camoufox[geoip] playwright fpgen Pillow PySocks PyYAML", ps_quote(&destination.join("Scripts/python.exe").to_string_lossy()))
    };
    Ok(format!(
        "# 若未安装 Python，请先执行（或从 python.org 安装 Python {} x64）\nwinget install -e --id Python.Python.{}\n\n# 已有 Python 时，可直接在下方选择其目录一键安装依赖，或在 PowerShell 手动执行：\npython -m venv {}\n{}\n\n# 安装完成后，选择或填入此解释器路径\n# {}",
        version, version,
        ps_quote(&destination.to_string_lossy()),
        install_cmd,
        destination.join("Scripts/python.exe").display()
    ))
}

#[cfg(test)]
pub(crate) mod test_support {
    use super::cache;
    use std::fs;
    use std::path::PathBuf;
    use std::sync::{atomic::{AtomicUsize, Ordering}, Mutex, MutexGuard};

    // Only tests sharing the process-wide runtime TASK need serialization.
    // Lock outside operation() so the nested busy check still exercises it.
    pub fn task_guard() -> MutexGuard<'static, ()> {
        static LOCK: Mutex<()> = Mutex::new(());
        LOCK.lock().unwrap_or_else(|err| err.into_inner())
    }

    pub struct TestDir(pub PathBuf);
    impl TestDir {
        pub fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let path = std::env::temp_dir().join(format!(
                "cacer-runtime-test-{}-{}-{}", std::process::id(),
                std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos(),
                NEXT.fetch_add(1, Ordering::Relaxed),
            ));
            // A bare directory is treated as an installed app and would use
            // the user's real runtime cache, even when TEMP is redirected.
            fs::create_dir(&path).unwrap();
            fs::create_dir(path.join("core")).unwrap();
            fs::write(path.join("core/cli.py"), "").unwrap();
            assert_eq!(cache(&path), path.join("runtime-cache"));
            Self(path)
        }
    }
    impl Drop for TestDir { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }
}

#[cfg(test)]
mod tests {
    use super::test_support::{task_guard, TestDir};
    use super::*;
    use zip::write::SimpleFileOptions;

    #[test]
    fn test_projects_do_not_share_runtime_settings_or_cache() {
        let first = TestDir::new();
        let second = TestDir::new();
        let first_cache = cache(&first.0);
        let second_cache = cache(&second.0);
        assert_ne!(first_cache, second_cache);
        let python = first_cache.join("local-venv-example/Scripts/python.exe");
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"test").unwrap();
        save_selected_python(&first.0, &python).unwrap();
        save_download_settings(&first.0, &DownloadSettings::default()).unwrap();
        assert_eq!(selected_python(&first.0), Some(python));
        assert!(!second_cache.join("python-path.txt").exists());
        assert!(!second_cache.join("download-settings.json").exists());
    }

    fn archive(path: &Path, name: &str, bytes: &[u8]) {
        let mut writer = zip::ZipWriter::new(File::create(path).unwrap());
        writer.start_file(name, SimpleFileOptions::default()).unwrap();
        writer.write_all(bytes).unwrap();
        writer.finish().unwrap();
    }
    #[test]
    fn extraction_rejects_windows_and_parent_paths() {
        let _task = task_guard();
        let dir = TestDir::new();
        for name in ["../escape", "C:/escape", "fonts/file:stream", "fonts\\escape"] {
            let zip = dir.0.join("bad.zip");
            archive(&zip, name, b"test");
            assert!(extract(&zip, &dir.0.join("out"), 4).is_err(), "{name}");
        }
        assert!(!dir.0.join("escape").exists());
    }
    #[test]
    fn extraction_checks_size_and_crc() {
        let _task = task_guard();
        let dir = TestDir::new();
        let zip = dir.0.join("good.zip");
        archive(&zip, "fonts/font.ttf", b"font");
        operation(|| extract(&zip, &dir.0.join("out"), 4)).unwrap();
        assert_eq!(fs::read(dir.0.join("out/fonts/font.ttf")).unwrap(), b"font");
        assert!(operation(|| extract(&zip, &dir.0.join("too-small"), 3)).is_err());
        assert!(operation(|| extract(&zip, &dir.0.join("too-large"), 5)).is_err());
    }
    #[test]
    fn cancellation_and_busy_are_reset_for_retry() {
        let _task = task_guard();
        assert!(operation(|| {
            assert!(operation(|| Ok(())).is_err());
            cancel();
            cancelled()
        }).is_err());
        assert!(!status().busy);
        assert!(operation(cancelled).is_ok());
    }
    #[test]
    fn cached_font_install_is_verified_and_atomic() {
        let _task = task_guard();
        let dir = TestDir::new();
        let runtime = dir.0.join("runtime");
        fs::create_dir_all(runtime.join("camoufox")).unwrap();
        fs::write(runtime.join("camoufox/camoufox.exe"), "engine").unwrap();
        let zip = dir.0.join("fonts.zip");
        archive(&zip, "font.ttf", b"font");
        let hash = operation(|| digest_file(&zip)).unwrap();
        let asset = serde_json::json!({
            "sha256": hash, "size": fs::metadata(&zip).unwrap().len(), "unpacked_size": 4,
            "url": "https://github.com/baseless1119/CacerBrowser/releases/download/v0.0.0/fonts.zip"
        });
        let manifest = serde_json::json!({"schema": 1, "engine_id": "a".repeat(64),
            "python_version": "3.14", "python": asset, "fonts": asset});
        fs::write(runtime.join("manifest.json"), manifest.to_string()).unwrap();
        let downloads = cache(&dir.0).join("downloads");
        fs::create_dir_all(&downloads).unwrap();
        fs::copy(&zip, downloads.join(format!("{hash}.zip"))).unwrap();
        let target = operation(|| install(&dir.0, "fonts", "")).unwrap();
        assert_eq!(prepared_engine(&dir.0).unwrap(), target);
        assert_eq!(fs::read(target.join("fonts/font.ttf")).unwrap(), b"font");
        assert_eq!(fs::read(target.join("camoufox.exe")).unwrap(), b"engine");
        assert_eq!(operation(|| install(&dir.0, "fonts", "")).unwrap(), target);
        // An invalid asset may never become a completed runtime.
        fs::remove_dir_all(&target).unwrap();
        fs::copy(&zip, downloads.join(format!("{hash}.zip"))).unwrap();
        let mut broken = manifest;
        broken["fonts"]["unpacked_size"] = 3.into();
        fs::write(runtime.join("manifest.json"), broken.to_string()).unwrap();
        assert!(operation(|| install(&dir.0, "fonts", "")).is_err());
        assert!(prepared_engine(&dir.0).is_none());
        assert!(!target.with_extension("staging").exists());
    }
    #[test]
    fn arbitrary_download_hosts_are_rejected() {
        let _task = task_guard();
        let dir = TestDir::new();
        let asset = Asset { sha256: "a".repeat(64), size: 4, unpacked_size: 4,
            url: "https://example.com/payload.zip".into() };
        assert!(operation(|| download(&dir.0, &asset, "", "test")).is_err());
    }
    #[test]
    fn download_settings_validate_mirrors_and_windows_proxy_lists() {
        assert_eq!(windows_proxy("http=127.0.0.1:8080;https=127.0.0.1:8081").as_deref(),
            Some("http://127.0.0.1:8081"));
        assert_eq!(windows_proxy("socks5://127.0.0.1:1080").as_deref(), Some("socks5://127.0.0.1:1080"));
        let dir = TestDir::new();
        for mirror in ["http://example.com", "file:///payload", "https://example.com/?url="] {
            assert!(save_download_settings(&dir.0, &DownloadSettings { mirror: mirror.into(), proxy: "".into() }).is_err());
        }
        let settings = DownloadSettings { proxy: "socks5://127.0.0.1:1080".into(), mirror: "https://example.com/cache".into() };
        save_download_settings(&dir.0, &settings).unwrap();
        assert_eq!(download_settings(&dir.0).unwrap().mirror, settings.mirror);
        update_download_settings(&dir.0, DownloadChange { proxy: String::new(), mirror: None }).unwrap();
        let updated = download_settings(&dir.0).unwrap();
        assert!(updated.proxy.is_empty());
        assert_eq!(updated.mirror, settings.mirror);
        save_download_settings(&dir.0, &DownloadSettings::default()).unwrap();
        assert!(download_settings(&dir.0).unwrap().proxy.is_empty());
        assert!(download_settings(&dir.0).unwrap().mirror.is_empty());
    }
    #[test]
    fn invalid_or_busy_preferences_are_preserved() {
        let dir = TestDir::new();
        let cache = cache(&dir.0);
        fs::create_dir_all(&cache).unwrap();
        let file = cache.join("download-settings.json");
        fs::write(&file, "{").unwrap();
        let change = || DownloadChange { proxy: String::new(), mirror: None };
        assert!(download_settings(&dir.0).is_err());
        assert!(update_download_settings(&dir.0, change()).is_err());
        assert_eq!(fs::read_to_string(&file).unwrap(), "{");
        fs::write(&file, "{}").unwrap();
        let lock = File::options().read(true).write(true).open(cache.join("download-settings.lock")).unwrap();
        lock.try_lock().unwrap();
        assert!(update_download_settings(&dir.0, change()).is_err());
        assert_eq!(fs::read_to_string(file).unwrap(), "{}");
    }
    #[test]
    fn mirror_responses_still_require_the_original_digest() {
        let _task = task_guard();
        use std::net::TcpListener;
        let dir = TestDir::new();
        let asset = Asset { sha256: format!("{:x}", Sha256::digest(b"good")), size: 4, unpacked_size: 4,
            url: "https://github.com/baseless1119/CacerBrowser/releases/download/v0.0.0/fonts.zip".into() };
        for (body, accepted) in [(b"good", true), (b"evil", false)] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}", listener.local_addr().unwrap());
            let worker = std::thread::spawn(move || {
                let (mut socket, _) = listener.accept().unwrap();
                socket.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
                let mut request = [0u8; 4096];
                assert!(socket.read(&mut request).unwrap() > 0);
                socket.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\n").unwrap();
                socket.write_all(body).unwrap();
            });
            let result = operation(|| download_attempt(&dir.0, &asset, &url, "", true, "test"));
            worker.join().unwrap();
            assert_eq!(result.is_ok(), accepted);
            let downloads = cache(&dir.0).join("downloads");
            assert!(!downloads.join(format!("{}.partial", asset.sha256)).exists());
            if let Ok(path) = result { fs::remove_file(path).unwrap(); }
        }
    }
    #[test]
    fn manual_commands_quote_paths() {
        assert_eq!(ps_quote("C:/it's a folder"), "'C:/it''s a folder'");
    }
    #[test]
    fn resolve_python_input_accepts_files_and_directories() {
        let dir = TestDir::new();
        let root_py = dir.0.join("install").join("python.exe");
        fs::create_dir_all(root_py.parent().unwrap()).unwrap();
        fs::write(&root_py, b"").unwrap();
        assert_eq!(resolve_python_input(&format!("\"{}\"", root_py.display())).unwrap(), root_py);
        assert_eq!(resolve_python_input(&root_py.parent().unwrap().to_string_lossy()).unwrap(), root_py);

        let venv_py = dir.0.join("myvenv").join("Scripts").join("python.exe");
        fs::create_dir_all(venv_py.parent().unwrap()).unwrap();
        fs::write(&venv_py, b"").unwrap();
        assert_eq!(resolve_python_input(&dir.0.join("myvenv").to_string_lossy()).unwrap(), venv_py);

        let dot_venv_py = dir.0.join("project").join(".venv").join("Scripts").join("python.exe");
        fs::create_dir_all(dot_venv_py.parent().unwrap()).unwrap();
        fs::write(&dot_venv_py, b"").unwrap();
        assert_eq!(resolve_python_input(&dir.0.join("project").to_string_lossy()).unwrap(), dot_venv_py);

        let empty_dir = dir.0.join("empty");
        fs::create_dir_all(&empty_dir).unwrap();
        assert!(resolve_python_input(&empty_dir.to_string_lossy()).is_err());
        assert!(resolve_python_input(&dir.0.join("missing").to_string_lossy()).is_err());
    }
    #[test]
    fn resolution_error_detection_matches_pip_messages() {
        assert!(is_resolution_error("ERROR: No matching distribution found for numpy==2.5.4"));
        assert!(is_resolution_error("ERROR: Package 'foo' requires a different Python: 3.11.0 not in '>=3.12' (Requires-Python)"));
        assert!(!is_resolution_error("ReadTimeoutError: HTTPSConnectionPool(host='pypi.org', port=443): Read timed out."));
    }
    #[test]
    fn manual_named_archive_and_import_archive_reuse_verified_zips() {
        let _task = task_guard();
        let dir = TestDir::new();
        let runtime_dir = dir.0.join("runtime");
        fs::create_dir_all(runtime_dir.join("camoufox")).unwrap();
        fs::write(runtime_dir.join("camoufox/camoufox.exe"), "engine").unwrap();
        let zip = dir.0.join("fonts-hans.zip");
        archive(&zip, "hans.ttf", b"font");
        let hash = operation(|| digest_file(&zip)).unwrap();
        let size = fs::metadata(&zip).unwrap().len();
        let asset = Asset {
            sha256: hash.clone(),
            size,
            unpacked_size: 4,
            url: "https://github.com/baseless1119/CacerBrowser/releases/download/runtime-1/fonts-hans.zip".into(),
        };
        let manifest = serde_json::json!({
            "schema": 2, "engine_id": "a".repeat(64), "python_version": "3.14",
            "python": {"sha256": "b".repeat(64), "size": 1, "unpacked_size": 1,
                "url": "https://github.com/baseless1119/CacerBrowser/releases/download/runtime-1/python-runtime.zip"},
            "font_packs": [
                {"id": "base", "name": "基础字体", "count": 1, "sha256": "c".repeat(64), "size": 1, "unpacked_size": 1,
                    "url": "https://github.com/baseless1119/CacerBrowser/releases/download/runtime-1/fonts-base.zip"},
                {"id": "hans", "name": "简体中文", "count": 1, "sha256": hash, "size": size, "unpacked_size": 4,
                    "url": asset.url}
            ],
            "font_index": {"files": {}}
        });
        fs::write(runtime_dir.join("manifest.json"), manifest.to_string()).unwrap();

        // Placing original filename in downloads_dir lets download() succeed offline.
        let dl = downloads_dir(&dir.0);
        fs::create_dir_all(&dl).unwrap();
        fs::copy(&zip, dl.join("fonts-hans.zip")).unwrap();
        let found = operation(|| download(&dir.0, &asset, "", "test")).unwrap();
        assert_eq!(found, dl.join("fonts-hans.zip"));

        // import_archive() identifies the pack by SHA256 and rejects mismatched files.
        fs::remove_file(dl.join("fonts-hans.zip")).unwrap();
        let imported = operation(|| import_archive(&dir.0, &zip.to_string_lossy())).unwrap();
        assert_eq!(imported["id"], "hans");
        assert!(dl.join(format!("{}.zip", asset.sha256)).is_file());

        let bad_zip = dir.0.join("other.zip");
        archive(&bad_zip, "bad.ttf", b"nope");
        assert!(operation(|| import_archive(&dir.0, &bad_zip.to_string_lossy())).is_err());
    }

    #[test]
    fn cache_inventory_never_removes_other_versions_or_unmarked_directories() {
        let dir = TestDir::new();
        let runtime_dir = dir.0.join("runtime");
        fs::create_dir_all(&runtime_dir).unwrap();
        let manifest_json = serde_json::json!({
            "schema": 2,
            "engine_id": "a".repeat(64),
            "python_version": "3.14.7",
            "python": {"sha256": "b".repeat(64), "size": 1, "unpacked_size": 1,
                "url": "https://github.com/baseless1119/CacerBrowser/releases/download/runtime-1/python-runtime.zip"},
            "font_packs": [
                {"id": "base", "name": "基础字体", "count": 1, "sha256": "c".repeat(64), "size": 1, "unpacked_size": 1,
                    "url": "https://github.com/baseless1119/CacerBrowser/releases/download/runtime-1/fonts-base.zip"}
            ],
            "font_index": {"files": {}}
        });
        fs::write(runtime_dir.join("manifest.json"), manifest_json.to_string()).unwrap();
        let m = manifest(&dir.0).unwrap();

        let c = cache(&dir.0);
        let active_engine = engine_dir(&dir.0, &m);
        let active_venv = c.join("local-venv-active1234567890");
        let stale_engine = c.join("engine-old0000000000000-deadbeef");
        let stale_python = c.join("python-old0000000000000");
        let stale_venv = c.join("local-venv-old0000000000000");
        let downloads = c.join("downloads");
        for d in [&active_engine, &active_venv, &stale_engine, &stale_python, &stale_venv, &downloads] {
            fs::create_dir_all(d).unwrap();
        }
        let active_py = active_venv.join("Scripts").join("python.exe");
        fs::create_dir_all(active_py.parent().unwrap()).unwrap();
        fs::write(&active_py, "py").unwrap();
        save_selected_python(&dir.0, &active_py).unwrap();

        let marked = c.join(format!("python-{}", "d".repeat(16)));
        fs::create_dir(&marked).unwrap();
        fs::write(marked.join(".complete"), "d".repeat(64)).unwrap();
        fs::write(marked.join("demo"), "abc").unwrap();
        let items = inactive_caches(&dir.0).unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0]["size"], 67);
        assert!(marked.join("demo").exists());
        assert!(active_engine.is_dir());
        assert!(active_venv.is_dir());
        assert!(downloads.is_dir());
        assert!(stale_engine.exists());
        assert!(stale_python.exists());
        assert!(stale_venv.exists());
    }
}

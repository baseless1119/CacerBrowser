//! Check GitHub for a newer Cacer build and fetch its installer through
//! mirrors that stay reachable from mainland China.
use crate::task::{self, TaskControl, TaskStatus};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::time::Duration;

const REPO: &str = "baseless1119/CacerBrowser";
const USER_AGENT: &str = "Cacer-updater";

#[derive(Clone, Serialize)]
pub struct UpdateInfo {
    pub current: String,
    pub latest: String,
    pub notes: String,
    pub name: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
    pub available: bool,
    pub kind: String,
}

pub type Status = TaskStatus;

static TASK: TaskControl = TaskControl::new();
static RELEASE: Mutex<Option<UpdateInfo>> = Mutex::new(None);
// Keep the verified metadata with the file even if a later update check runs.
static DOWNLOADED: Mutex<Option<(PathBuf, UpdateInfo)>> = Mutex::new(None);

pub fn status() -> Status { TASK.status() }
pub fn cancel() { TASK.cancel(); }

#[allow(dead_code)]
fn progress(message: &str, downloaded: u64, total: u64) {
    TASK.progress(message, downloaded, total);
}

fn updates_dir(root: &Path) -> PathBuf {
    super::runtime::cache(root).join("updates")
}

fn client(proxy: &str, direct: bool, timeout: u64) -> Result<reqwest::Client, String> {
    let mut builder = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(8))
        .timeout(Duration::from_secs(timeout))
        .user_agent(USER_AGENT);
    if direct { builder = builder.no_proxy(); }
    if !proxy.trim().is_empty() {
        builder = builder.proxy(reqwest::Proxy::all(proxy.trim()).map_err(|e| e.to_string())?);
    }
    builder.build().map_err(|e| e.to_string())
}

fn release_digest(asset: &serde_json::Value) -> Result<String, String> {
    let hash = asset["digest"].as_str().and_then(|value| value.strip_prefix("sha256:"))
        .filter(|hash| hash.len() == 64 && hash.bytes().all(|byte| byte.is_ascii_hexdigit()))
        .ok_or("GitHub 官方元数据缺少有效 SHA256，无法安全安装此更新")?;
    Ok(hash.to_ascii_lowercase())
}

fn parse_version(text: &str) -> Option<(u64, u64, u64)> {
    let core = text.trim().trim_start_matches(['v', 'V']).split(['-', '+']).next()?;
    let mut parts = core.split('.');
    Some((
        parts.next()?.parse().ok()?,
        parts.next().unwrap_or("0").parse().ok()?,
        parts.next().unwrap_or("0").parse().ok()?,
    ))
}

fn validate_asset_url(url: &str) -> Result<(), String> {
    let parsed = reqwest::Url::parse(url).map_err(|_| "更新地址无效".to_string())?;
    let prefix = format!("/{REPO}/releases/download/");
    let lower_path = parsed.path().to_ascii_lowercase();
    if parsed.scheme() != "https" || parsed.host_str() != Some("github.com")
        || !parsed.path().starts_with(&prefix)
        || !(lower_path.ends_with("-setup.exe") || lower_path.ends_with("-patch.zip")) {
        return Err("更新地址不属于项目 Release".into());
    }
    Ok(())
}

fn can_hot_patch_install(root: &Path) -> bool {
    if !root.join("cacer-manager.exe").is_file() {
        return false;
    }
    let probe = root.join(format!(".cacer-write-check-{}", std::process::id()));
    let ok = fs::write(&probe, b"ok").is_ok();
    let _ = fs::remove_file(&probe);
    ok
}

fn parse_release_for(
    release: &serde_json::Value,
    current: &str,
    local_engine_id: Option<&str>,
    can_hot_patch: bool,
) -> Result<UpdateInfo, String> {
    let tag = release["tag_name"].as_str().ok_or("版本信息缺少 tag")?;
    let latest = tag.trim().trim_start_matches(['v', 'V']).to_string();
    let version = parse_version(&latest).ok_or("版本号格式无效")?;
    let assets = release["assets"].as_array().ok_or("版本信息缺少安装包")?;

    let patch_asset = if can_hot_patch {
        local_engine_id
            .filter(|eid| eid.len() >= 12)
            .and_then(|eid| {
                let suffix = format!("-e{}-patch.zip", eid[..12].to_ascii_lowercase());
                assets.iter().find(|asset| {
                    asset["name"].as_str().unwrap_or("").to_ascii_lowercase().ends_with(&suffix)
                })
            })
    } else {
        None
    };

    let (asset, kind) = if let Some(patch) = patch_asset {
        (patch, "patch")
    } else {
        let installer = assets.iter()
            .find(|asset| asset["name"].as_str().unwrap_or("").to_ascii_lowercase().ends_with("-setup.exe"))
            .ok_or("该版本没有 Windows 安装包")?;
        (installer, "installer")
    };

    let url = asset["browser_download_url"].as_str().unwrap_or("").to_string();
    validate_asset_url(&url)?;
    let name = asset["name"].as_str().unwrap_or("cacer-setup.exe").to_string();
    let notes: String = release["body"].as_str().unwrap_or("").trim().chars().take(4000).collect();
    Ok(UpdateInfo {
        current: current.into(),
        available: version > parse_version(current).unwrap_or((0, 0, 0)),
        latest,
        notes,
        name,
        size: asset["size"].as_u64().filter(|size| *size > 0).ok_or("安装包大小无效")?,
        sha256: release_digest(asset)?,
        url,
        kind: kind.into(),
    })
}

#[cfg(test)]
fn parse_release(release: &serde_json::Value, current: &str) -> Result<UpdateInfo, String> {
    parse_release_for(release, current, None, false)
}

/// Only GitHub's HTTPS API may supply the expected digest. Download mirrors
/// must never supply both an executable and the hash used to authenticate it.
pub fn check(root: &Path) -> Result<UpdateInfo, String> {
    let current = env!("CARGO_PKG_VERSION");
    let endpoint = format!("https://api.github.com/repos/{REPO}/releases/latest");
    let settings = super::runtime::download_settings(root)?;
    let mut attempts = Vec::new();
    if !settings.proxy.trim().is_empty() { attempts.push((settings.proxy, false)); }
    if let Some(proxy) = task::system_proxy_url() { attempts.push((proxy, false)); }
    attempts.push((String::new(), false));
    attempts.push((String::new(), true));
    let local_engine_id = super::runtime::manifest(root).ok().map(|m| m.engine_id);
    let allow_hot_patch = can_hot_patch_install(root);
    let mut last_error = String::new();
    for (attempt_proxy, direct) in attempts {
        let Ok(client) = client(&attempt_proxy, direct, 20) else { continue };
        let response = tauri::async_runtime::block_on(async {
            client.get(&endpoint)
                .header("Accept", "application/vnd.github+json")
                .send().await
                .and_then(|response| response.error_for_status())
        });
        let body = match response {
            Ok(response) if response.url().scheme() == "https"
                && response.url().host_str() == Some("api.github.com") =>
                tauri::async_runtime::block_on(response.text()).map_err(|e| e.to_string()),
            Ok(_) => Err("官方更新元数据被重定向到非 GitHub 地址".into()),
            Err(error) => Err(error.to_string()),
        };
        match body.map_err(|e| format!("请求失败：{e}"))
            .and_then(|text| serde_json::from_str::<serde_json::Value>(&text)
                .map_err(|e| format!("解析失败：{e}")))
            .and_then(|json| parse_release_for(&json, current, local_engine_id.as_deref(), allow_hot_patch)) {
            Ok(info) => {
                *RELEASE.lock().unwrap() = Some(info.clone());
                return Ok(info);
            }
            Err(error) => last_error = error,
        }
    }
    Err(format!("无法从 GitHub 官方 API 验证更新：{last_error}"))
}

fn safe_name(name: &str) -> Result<String, String> {
    let lower = name.to_ascii_lowercase();
    if name.is_empty() || name.len() > 140
        || !(lower.ends_with("-setup.exe") || lower.ends_with("-patch.zip"))
        || !name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.')) {
        return Err("更新包名称无效".into());
    }
    Ok(name.to_string())
}

fn verify_artifact(path: &Path, size: u64, expected: &str, require_mz: bool) -> Result<(), String> {
    let Ok(metadata) = fs::metadata(path) else { return Err("更新包不存在".into()); };
    if !metadata.is_file() || (size > 0 && metadata.len() != size) {
        return Err("更新包不完整，请重新下载".into());
    }
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let mut digest = Sha256::new();
    let mut buffer = [0u8; 128 * 1024];
    let mut checked_magic = !require_mz;
    loop {
        let length = file.read(&mut buffer).map_err(|e| e.to_string())?;
        if length == 0 { break; }
        if !checked_magic {
            if length < 2 || &buffer[..2] != b"MZ" {
                return Err("下载内容不是有效的安装程序".into());
            }
            checked_magic = true;
        }
        digest.update(&buffer[..length]);
    }
    if format!("{:x}", digest.finalize()) != expected {
        return Err("更新包 SHA256 校验失败，请重新下载".into());
    }
    Ok(())
}

pub fn download(root: &Path, expected: &str) -> Result<String, String> {
    let info = RELEASE.lock().unwrap().clone().ok_or("请先检查更新")?;
    if !info.available { return Err("当前已是最新版本".into()); }
    if expected != info.sha256 { return Err("可用的更新包已经变化，请重新检查更新".into()); }
    TASK.run("更新下载正在进行", "正在准备下载", info.size, "更新包下载完成", || {
        let path = fetch(root, &info)?;
        *DOWNLOADED.lock().unwrap() = Some((PathBuf::from(&path), info));
        Ok(path)
    })
}

fn fetch(root: &Path, info: &UpdateInfo) -> Result<String, String> {
    let directory = updates_dir(root);
    fs::create_dir_all(&directory).map_err(|e| e.to_string())?;
    let target = directory.join(safe_name(&info.name)?);
    let is_patch = info.kind == "patch";
    if verify_artifact(&target, info.size, &info.sha256, !is_patch).is_ok() {
        return Ok(target.to_string_lossy().into_owned());
    }
    let settings = super::runtime::download_settings(root)?;
    let mut routes: Vec<crate::downloader::Route> = Vec::new();
    if !settings.proxy.trim().is_empty() {
        routes.push(crate::downloader::Route {
            url: info.url.clone(),
            proxy: settings.proxy.clone(),
            direct: false,
            label: "GitHub · 指定代理".into(),
            key: format!("proxy:{}", settings.proxy),
            is_origin: true,
            explicit_proxy: true,
        });
    }
    if let Some(proxy) = task::system_proxy_url() {
        routes.push(crate::downloader::Route {
            url: info.url.clone(),
            proxy: proxy.clone(),
            direct: false,
            label: "GitHub · 系统代理".into(),
            key: format!("sysproxy:{proxy}"),
            is_origin: true,
            explicit_proxy: false,
        });
    }
    let custom_mirror = settings.mirror.trim().trim_end_matches('/');
    if !custom_mirror.is_empty() {
        let host = custom_mirror.trim_start_matches("https://");
        routes.push(crate::downloader::Route {
            url: format!("{custom_mirror}/{}", info.url),
            proxy: String::new(),
            direct: true,
            label: format!("自定义镜像 {host}"),
            key: format!("custom-mirror:{custom_mirror}"),
            is_origin: false,
            explicit_proxy: false,
        });
    }
    for mirror in task::MIRRORS {
        let host = mirror.trim_start_matches("https://");
        routes.push(crate::downloader::Route {
            url: format!("{mirror}/{}", info.url),
            proxy: String::new(),
            direct: true,
            label: format!("镜像 {host}"),
            key: format!("mirror:{host}"),
            is_origin: false,
            explicit_proxy: false,
        });
    }
    routes.push(crate::downloader::Route {
        url: info.url.clone(),
        proxy: String::new(),
        direct: false,
        label: "GitHub".into(),
        key: "env-proxy".into(),
        is_origin: true,
        explicit_proxy: false,
    });
    routes.push(crate::downloader::Route {
        url: info.url.clone(),
        proxy: String::new(),
        direct: true,
        label: "GitHub 直连".into(),
        key: "direct".into(),
        is_origin: true,
        explicit_proxy: false,
    });
    let label = format!("正在下载 Cacer {}", info.latest);
    let spec = crate::downloader::FetchSpec {
        target: &target,
        expected_size: info.size,
        expected_sha256: &info.sha256,
        require_mz_magic: !is_patch,
        label: &label,
        user_agent: USER_AGENT,
        cancel_msg: "已取消下载",
        origin_url: &info.url,
    };
    let saved = crate::downloader::fetch(&TASK, &spec, routes)?;
    Ok(saved.to_string_lossy().into_owned())
}

#[cfg(test)]
fn attempt(target: &Path, url: &str, proxy: &str, direct: bool, size: u64, expected: &str, label: &str) -> Result<(), String> {
    let route = crate::downloader::Route {
        url: url.to_string(),
        proxy: proxy.to_string(),
        direct,
        label: label.to_string(),
        key: format!("test:{url}"),
        is_origin: true,
        explicit_proxy: !proxy.trim().is_empty(),
    };
    let spec = crate::downloader::FetchSpec {
        target,
        expected_size: size,
        expected_sha256: expected,
        require_mz_magic: true,
        label,
        user_agent: USER_AGENT,
        cancel_msg: "已取消下载",
        origin_url: url,
    };
    crate::downloader::fetch(&TASK, &spec, vec![route]).map(|_| ())
}

/// Apply a downloaded update:
/// - For incremental `-patch.zip`: double-check `engine_id` inside `patch-meta.json`,
///   extract `cacer-updater.exe` from the verified archive into `%TEMP%`, and spawn it
///   to overwrite app files in-place and relaunch Cacer without uninstalling/reinstalling.
/// - For full `-setup.exe`: launch the NSIS installer with `/UPDATE`.
pub fn install(root: &Path, expected: &str) -> Result<PathBuf, String> {
    let (recorded, info) = DOWNLOADED.lock().unwrap().clone().ok_or("请先下载更新包")?;
    if expected != info.sha256 { return Err("待安装版本已变化，请重新检查更新".into()); }
    let directory = updates_dir(root).canonicalize().map_err(|_| "更新缓存目录不存在".to_string())?;
    let path = recorded.canonicalize().map_err(|_| "更新包已被移除，请重新下载".to_string())?;
    if !path.starts_with(&directory) || !path.is_file() {
        return Err("更新包路径无效".into());
    }
    let name = path.file_name().and_then(|name| name.to_str()).unwrap_or("").to_ascii_lowercase();
    if info.kind == "patch" {
        if !name.ends_with("-patch.zip") {
            return Err("增量更新包名称无效".into());
        }
        verify_artifact(&path, info.size, &info.sha256, false)?;
        let local_engine = super::runtime::manifest(root)?.engine_id;
        let file = File::open(&path).map_err(|e| format!("无法打开补丁包：{e}"))?;
        let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("无效的补丁压缩包：{e}"))?;
        {
            let mut meta_entry = archive.by_name("patch-meta.json")
                .map_err(|_| "补丁包缺少 patch-meta.json".to_string())?;
            let mut meta_text = String::new();
            meta_entry.read_to_string(&mut meta_text).map_err(|e| e.to_string())?;
            let meta: serde_json::Value = serde_json::from_str(&meta_text).map_err(|e| e.to_string())?;
            if meta["engine_id"].as_str() != Some(local_engine.as_str()) {
                return Err("该补丁与当前浏览器引擎不匹配，请使用完整安装包更新".into());
            }
        }
        let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default().as_nanos();
        let updater_dir = std::env::temp_dir().join(format!("cacer-updater-{}-{nonce}", std::process::id()));
        fs::create_dir_all(&updater_dir).map_err(|e| format!("无法准备更新器目录：{e}"))?;
        let updater_tmp = updater_dir.join("cacer-updater.exe");
        {
            let mut updater_entry = archive.by_name("cacer-updater.exe")
                .map_err(|_| "补丁包缺少 cacer-updater.exe".to_string())?;
            let mut out = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&updater_tmp)
                .map_err(|e| format!("无法准备更新器：{e}"))?;
            let mut buf = [0u8; 64 * 1024];
            loop {
                let n = updater_entry.read(&mut buf).map_err(|e| e.to_string())?;
                if n == 0 { break; }
                std::io::Write::write_all(&mut out, &buf[..n]).map_err(|e| e.to_string())?;
            }
            out.sync_all().map_err(|e| format!("无法刷写更新器：{e}"))?;
        }
        let patch_arg = strip_verbatim(&path);
        let launch_exe = root.join("cacer-manager.exe");
        Command::new(&updater_tmp)
            .args([
                "--pid",
                &std::process::id().to_string(),
                "--install-dir",
                &strip_verbatim(root).to_string_lossy(),
                "--patch",
                &patch_arg.to_string_lossy(),
                "--sha256",
                &info.sha256,
                "--data-root",
                &strip_verbatim(&super::storage_root(root)).to_string_lossy(),
                "--launch",
                &strip_verbatim(&launch_exe).to_string_lossy(),
            ])
            .spawn()
            .map_err(|e| format!("无法启动原地更新器：{e}"))?;
        return Ok(path);
    }

    if !name.ends_with("-setup.exe") {
        return Err("更新包名称无效".into());
    }
    verify_artifact(&path, info.size, &info.sha256, true)?;
    let installer_arg = strip_verbatim(&path);
    Command::new(&installer_arg).arg("/UPDATE").spawn().map_err(|e| format!("无法启动安装程序：{e}"))?;
    Ok(path)
}

fn strip_verbatim(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let raw = path.to_string_lossy();
        if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
            return PathBuf::from(format!(r"\\{rest}"));
        }
        if let Some(rest) = raw.strip_prefix(r"\\?\") {
            if rest.len() < 248 {
                return PathBuf::from(rest);
            }
        }
    }
    path.to_path_buf()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn version_comparison_ignores_prefix_and_suffix() {
        assert!(parse_version("v0.2.0") > parse_version("0.1.0"));
        assert!(parse_version("1.0.0-beta.1") > parse_version("0.9.9"));
        assert_eq!(parse_version("v1"), Some((1, 0, 0)));
        assert_eq!(parse_version("bad"), None);
    }

    #[test]
    fn release_asset_must_come_from_this_repo() {
        assert!(validate_asset_url(&format!(
            "https://github.com/{REPO}/releases/download/v0.2.0/Cacer_0.2.0_windows_x64-setup.exe")).is_ok());
        for url in [
            "https://github.com/other/repo/releases/download/v1/a-setup.exe",
            "https://example.com/baseless1119/CacerBrowser/releases/download/v1/a-setup.exe",
            "http://github.com/baseless1119/CacerBrowser/releases/download/v1/a-setup.exe",
            "https://github.com/baseless1119/CacerBrowser/releases/download/v1/a.zip",
        ] {
            assert!(validate_asset_url(url).is_err(), "{url}");
        }
        assert!(safe_name("Cacer_0.2.0_windows_x64-setup.exe").is_ok());
        assert!(safe_name("../evil-setup.exe").is_err());
    }

    #[test]
    fn mirror_download_and_cached_file_require_the_trusted_digest() {
        use std::net::TcpListener;
        let directory = std::env::temp_dir().join(format!("cacer-update-test-{}", std::process::id()));
        fs::create_dir_all(&directory).unwrap();
        let target = directory.join("test-setup.exe");
        let expected = format!("{:x}", Sha256::digest(b"MZgood"));
        for bytes in [b"MZevil", b"MZgood"] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}/installer", listener.local_addr().unwrap());
            let server = std::thread::spawn(move || {
                let (mut connection, _) = listener.accept().unwrap();
                let mut request = [0; 4096];
                let _ = connection.read(&mut request);
                connection.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\n").unwrap();
                connection.write_all(bytes).unwrap();
            });
            let result = attempt(&target, &url, "", true, 6, &expected, "test");
            server.join().unwrap();
            if bytes == b"MZevil" {
                assert!(result.unwrap_err().contains("SHA256"));
                assert!(!target.exists());
                assert!(!target.with_extension("partial").exists());
            } else {
                result.unwrap();
                verify_artifact(&target, 6, &expected, true).unwrap();
            }
        }
        fs::write(&target, b"MZevil").unwrap();
        assert!(verify_artifact(&target, 6, &expected, true).is_err());
        // The execution path must recheck the bytes, not just trust download's result.
        let info = UpdateInfo {
            current: "0.1.0".into(), latest: "0.2.0".into(), notes: "".into(),
            name: "test-setup.exe".into(), url: "".into(), size: 6,
            sha256: expected.clone(), available: true, kind: "installer".into(),
        };
        let root = directory.join("project");
        fs::create_dir_all(root.join("core")).unwrap();
        fs::write(root.join("core/cli.py"), "").unwrap();
        let updates = updates_dir(&root);
        fs::create_dir_all(&updates).unwrap();
        let cached = updates.join("test-setup.exe");
        fs::copy(&target, &cached).unwrap();
        *DOWNLOADED.lock().unwrap() = Some((cached, info));
        assert!(install(&root, "another").unwrap_err().contains("版本已变化"));
        assert!(install(&root, &expected).unwrap_err().contains("SHA256"));
        *DOWNLOADED.lock().unwrap() = None;
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn release_json_picks_the_windows_installer() {
        let json: serde_json::Value = serde_json::from_str(r#"{
            "tag_name": "v0.2.0",
            "body": "notes",
            "assets": [
                {"name": "fonts.zip", "browser_download_url": "https://github.com/baseless1119/CacerBrowser/releases/download/v0.2.0/fonts.zip", "size": 10},
                {"name": "Cacer_0.2.0_windows_x64-setup.exe", "browser_download_url": "https://github.com/baseless1119/CacerBrowser/releases/download/v0.2.0/Cacer_0.2.0_windows_x64-setup.exe", "size": 20, "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
            ]
        }"#).unwrap();
        let info = parse_release(&json, "0.1.0").unwrap();
        assert!(info.available);
        assert_eq!(info.latest, "0.2.0");
        assert_eq!(info.size, 20);
        assert_eq!(info.sha256, "a".repeat(64));
        let mut missing = json.clone();
        missing["assets"][1]["digest"] = serde_json::Value::Null;
        assert!(parse_release(&missing, "0.1.0").is_err());
        missing["assets"][1]["digest"] = "sha256:invalid".into();
        assert!(parse_release(&missing, "0.1.0").is_err());
        assert!(info.name.ends_with("-setup.exe"));
        assert_eq!(info.kind, "installer");
    }

    #[test]
    fn release_json_prefers_matching_engine_patch_and_falls_back_on_mismatch() {
        let json: serde_json::Value = serde_json::from_str(r#"{
            "tag_name": "v0.2.0",
            "body": "notes",
            "assets": [
                {"name": "Cacer_0.2.0_windows_x64-setup.exe", "browser_download_url": "https://github.com/baseless1119/CacerBrowser/releases/download/v0.2.0/Cacer_0.2.0_windows_x64-setup.exe", "size": 90000000, "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
                {"name": "Cacer_0.2.0_windows_x64-e7188a7ae79f5-patch.zip", "browser_download_url": "https://github.com/baseless1119/CacerBrowser/releases/download/v0.2.0/Cacer_0.2.0_windows_x64-e7188a7ae79f5-patch.zip", "size": 3500000, "digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}
            ]
        }"#).unwrap();
        let eid = "7188a7ae79f592e4000000000000000000000000000000000000000000000000";
        let patch = parse_release_for(&json, "0.1.20", Some(eid), true).unwrap();
        assert_eq!(patch.kind, "patch");
        assert!(patch.name.ends_with("-patch.zip"));
        assert_eq!(patch.size, 3500000);

        let mismatch = parse_release_for(&json, "0.1.20", Some("99999999999900000000"), true).unwrap();
        assert_eq!(mismatch.kind, "installer");
        assert!(mismatch.name.ends_with("-setup.exe"));

        let readonly = parse_release_for(&json, "0.1.20", Some(eid), false).unwrap();
        assert_eq!(readonly.kind, "installer");
    }
}

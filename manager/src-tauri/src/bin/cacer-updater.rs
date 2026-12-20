//! Independent in-place hot-updater for Cacer.
//!
//! Extracted to `%TEMP%` and launched by `cacer-manager.exe` right before it
//! exits. Waits for the main executable to unlock, backs up replaced files,
//! extracts the verified `-patch.zip` (only `cacer-manager.exe`, `resources/core/`,
//! and runtime manifests — leaving the ~85 MB Camoufox engine untouched), rolls
//! back automatically on any error, and relaunches the updated `cacer-manager.exe`.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, Write};
use sha2::{Digest, Sha256};
#[path = "../install_guard.rs"]
mod install_guard;
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

struct Args {
    install_dir: PathBuf,
    patch_zip: PathBuf,
    launch_exe: PathBuf,
    data_root: PathBuf,
    sha256: Option<String>,
}

fn default_data_root(install_dir: &Path) -> PathBuf {
    // Managers released before the guard was added do not pass --data-root.
    if install_dir.join("core/cli.py").is_file() {
        return install_dir.join("data");
    }
    let Some(local) = std::env::var_os("LOCALAPPDATA").map(PathBuf::from) else {
        return install_dir.join("data");
    };
    let current = local.join("Cacer");
    let legacy = local.join("ShadowFox");
    if !current.exists() && legacy.is_dir() { legacy.join("data") } else { current.join("data") }
}

fn parse_args() -> Result<Args, String> {
    let mut install_dir = None;
    let mut patch_zip = None;
    let mut launch_exe = None;
    let mut data = None;
    let mut sha256 = None;
    let mut iter = std::env::args().skip(1);
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--install-dir" => install_dir = iter.next().map(PathBuf::from),
            "--patch" => patch_zip = iter.next().map(PathBuf::from),
            "--launch" => launch_exe = iter.next().map(PathBuf::from),
            "--data-root" => data = iter.next().map(PathBuf::from),
            "--sha256" => sha256 = Some(iter.next().ok_or("missing SHA256")?),
            "--pid" => { let _ = iter.next(); }
            _ => {}
        }
    }
    let install_dir = install_dir.ok_or("missing --install-dir")?;
    let patch_zip = patch_zip.ok_or("missing --patch")?;
    let launch_exe = launch_exe.unwrap_or_else(|| install_dir.join("cacer-manager.exe"));
    let expected_exe = install_dir.join("cacer-manager.exe");
    let same_exe = match (launch_exe.canonicalize(), expected_exe.canonicalize()) {
        (Ok(a), Ok(b)) => a == b,
        _ => launch_exe.to_string_lossy().replace('/', "\\").eq_ignore_ascii_case(
            &expected_exe.to_string_lossy().replace('/', "\\"),
        ),
    };
    if !same_exe { return Err("启动目标无效".into()); }
    let data_root = data.unwrap_or_else(|| default_data_root(&install_dir));
    Ok(Args { install_dir, patch_zip, launch_exe, data_root, sha256 })
}

fn wait_for_unlock(exe: &Path, timeout: Duration) -> Result<(), String> {
    let started = Instant::now();
    while started.elapsed() < timeout {
        if !exe.exists() {
            return Ok(());
        }
        if OpenOptions::new().read(true).write(true).open(exe).is_ok() {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(150));
    }
    Err(format!("主程序未能在超时内退出：{}", exe.display()))
}

fn is_allowed_patch_entry(rel: &str) -> bool {
    let norm = rel.replace('\\', "/");
    if norm == "cacer-manager.exe"
        || norm == "resources/runtime/manifest.json"
        || norm == "resources/runtime/requirements.txt"
    {
        return true;
    }
    norm.starts_with("resources/core/") && !norm.ends_with('/')
}

fn safe_relative_path(name: &str) -> Option<PathBuf> {
    let path = Path::new(name);
    if path.is_absolute() || name.contains(':') {
        return None;
    }
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::Normal(part) => out.push(part),
            _ => return None,
        }
    }
    (!out.as_os_str().is_empty()).then_some(out)
}

fn backup_file(install_dir: &Path, backup_dir: &Path, rel: &Path) -> Result<bool, String> {
    let src = install_dir.join(rel);
    if !src.try_exists().map_err(|e| format!("无法检查更新目标：{e}"))? {
        return Ok(false);
    }
    if !src.is_file() {
        return Err(format!("更新目标不是文件：{}", rel.display()));
    }
    let dst = backup_dir.join(rel);
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("创建备份目录失败：{e}"))?;
    }
    fs::copy(&src, &dst).map_err(|e| format!("备份旧文件失败（{}）：{e}", rel.display()))?;
    Ok(true)
}

fn rollback(install_dir: &Path, backup_dir: &Path, applied: &[(PathBuf, bool)]) -> Result<(), String> {
    let mut errors = Vec::new();
    for (idx, (rel, existed)) in applied.iter().rev().enumerate() {
        let src = backup_dir.join(rel);
        let dst = install_dir.join(rel);
        let result = if *existed {
            let mut last_err = None;
            let mut ok = false;
            for attempt in 0..10 {
                let tmp = backup_dir.join(format!("rollback-{idx}.tmp"));
                let step = (|| -> Result<(), std::io::Error> {
                    if let Some(parent) = dst.parent() {
                        fs::create_dir_all(parent)?;
                    }
                    fs::copy(&src, &tmp)?;
                    if let Ok(f) = File::open(&tmp) {
                        let _ = f.sync_all();
                    }
                    fs::rename(&tmp, &dst)?;
                    Ok(())
                })();
                match step {
                    Ok(()) => { ok = true; break; }
                    Err(e) => {
                        let _ = fs::remove_file(&tmp);
                        last_err = Some(e);
                        if attempt + 1 < 10 {
                            thread::sleep(Duration::from_millis(150));
                        }
                    }
                }
            }
            if ok { Ok(()) } else { Err(last_err.unwrap()) }
        } else {
            fs::remove_file(&dst).or_else(|e| {
                if e.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(e) }
            })
        };
        if let Err(e) = result {
            errors.push(format!("{}：{e}", rel.display()));
        }
    }
    if errors.is_empty() { Ok(()) } else { Err(errors.join("，")) }
}

fn collect_obsolete_py_files(dir: &Path, install_root: &Path, keep: &HashSet<String>, out: &mut Vec<PathBuf>) -> Result<(), String> {
    for entry in fs::read_dir(dir).map_err(|e| format!("无法检查旧文件：{e}"))? {
        let item = entry.map_err(|e| format!("无法读取旧文件：{e}"))?;
        let p = item.path();
        let ftype = item.file_type().map_err(|e| format!("无法读取文件类型：{e}"))?;
        if ftype.is_dir() {
            collect_obsolete_py_files(&p, install_root, keep, out)?;
        } else if ftype.is_file()
            && p.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case("py"))
        {
            if let Ok(rel) = p.strip_prefix(install_root) {
                let norm = rel.to_string_lossy().replace('\\', "/").to_ascii_lowercase();
                if !keep.contains(&norm) {
                    out.push(rel.to_path_buf());
                }
            }
        }
    }
    Ok(())
}

#[derive(Debug)]
struct Applied {
    backup_dir: PathBuf,
    changes: Vec<(PathBuf, bool)>,
}

fn append_change(journal: &mut File, rel: &Path, existed: bool) -> Result<(), String> {
    let item = serde_json::json!({ "path": rel, "existed": existed });
    writeln!(journal, "{item}").and_then(|_| journal.sync_all())
        .map_err(|e| format!("无法写入更新恢复清单：{e}"))
}

fn apply_patch(args: &Args) -> Result<Applied, String> {
    let mut file = File::open(&args.patch_zip).map_err(|e| format!("无法打开更新补丁包：{e}"))?;
    if let Some(expected) = &args.sha256 {
        let mut hash = Sha256::new();
        let mut buf = [0u8; 65536];
        loop {
            let n = file.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 { break; }
            hash.update(&buf[..n]);
        }
        if !format!("{:x}", hash.finalize()).eq_ignore_ascii_case(expected) {
            return Err("补丁包已改变，请重新下载更新".into());
        }
        file.rewind().map_err(|e| e.to_string())?;
    }
    let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("无效的补丁压缩包：{e}"))?;

    // Validate all entries before touching any file on disk.
    const MAX_PATCH_UNCOMPRESSED: u64 = 512 * 1024 * 1024;
    let mut total_uncompressed = 0u64;
    let mut entries: Vec<(usize, PathBuf)> = Vec::new();
    let mut seen = HashSet::new();
    let mut new_core_files: HashSet<String> = HashSet::new();
    for i in 0..archive.len() {
        let entry = archive.by_index(i).map_err(|e| format!("读取补丁条目失败：{e}"))?;
        let raw_name = entry.name().to_string();
        if entry.is_dir() || raw_name == "patch-meta.json" || raw_name == "cacer-updater.exe" {
            continue;
        }
        if !is_allowed_patch_entry(&raw_name) {
            continue;
        }
        if entry.unix_mode().is_some_and(|m| m & 0o170000 == 0o120000) {
            return Err(format!("补丁包含不允许的符号链接：{raw_name}"));
        }
        total_uncompressed = total_uncompressed.checked_add(entry.size()).ok_or("补丁解压大小溢出")?;
        if total_uncompressed > MAX_PATCH_UNCOMPRESSED {
            return Err("补丁解压体积超过安全限制".into());
        }
        let rel = safe_relative_path(&raw_name).ok_or_else(|| format!("补丁包含非法路径：{raw_name}"))?;
        let norm_lower = rel.to_string_lossy().replace('\\', "/").to_ascii_lowercase();
        if !seen.insert(norm_lower.clone()) {
            return Err(format!("补丁包含重复项：{}", rel.display()));
        }
        if norm_lower.starts_with("resources/core/") {
            new_core_files.insert(norm_lower);
        }
        entries.push((i, rel));
    }
    for required in ["cacer-manager.exe", "resources/core/cli.py", "resources/core/bootstrap.py", "resources/runtime/manifest.json"] {
        if !entries.iter().any(|(_, path)| path == Path::new(required)) {
            return Err(format!("补丁包缺少 {required}，已取消安装"));
        }
    }

    let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map_err(|e| format!("无法取得备份时间：{e}"))?.as_nanos();
    let backup_dir = args.install_dir.join(format!(".update-backup-{}-{stamp}", std::process::id()));
    fs::create_dir(&backup_dir).map_err(|e| format!("安装目录不可写：{e}"))?;

    let mut applied: Vec<(PathBuf, bool)> = Vec::new();
    let result = (|| -> Result<(), String> {
        let mut journal = File::create(backup_dir.join("changes.jsonl")).map_err(|e| e.to_string())?;
        for (idx, rel) in &entries {
            let existed = backup_file(&args.install_dir, &backup_dir, rel)?;
            let mut entry = archive.by_index(*idx).map_err(|e| e.to_string())?;
            let dest = args.install_dir.join(rel);
            if let Some(parent) = dest.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            let tmp = backup_dir.join(format!("pending-{idx}.tmp"));
            let mut out = File::create(&tmp).map_err(|e| format!("写入失败（{}）：{e}", rel.display()))?;
            let mut buf = [0u8; 64 * 1024];
            loop {
                let n = entry.read(&mut buf).map_err(|e| e.to_string())?;
                if n == 0 { break; }
                out.write_all(&buf[..n]).map_err(|e| e.to_string())?;
            }
            out.sync_all().map_err(|e| e.to_string())?;
            drop(out);
            append_change(&mut journal, rel, existed)?;
            // Same volume: replace in one rename without an unlink window.
            fs::rename(&tmp, &dest).map_err(|e| format!("替换失败（{}）：{e}", rel.display()))?;
            applied.push((rel.clone(), existed));
        }

        // Clean up obsolete .py files inside resources/core (recursively, case-insensitive) if removed in the new version.
        let core_dir = args.install_dir.join("resources").join("core");
        if core_dir.is_dir() && !new_core_files.is_empty() {
            let mut obsolete = Vec::new();
            collect_obsolete_py_files(&core_dir, &args.install_dir, &new_core_files, &mut obsolete)?;
            for rel in obsolete {
                let p = args.install_dir.join(&rel);
                if backup_file(&args.install_dir, &backup_dir, &rel)? {
                    append_change(&mut journal, &rel, true)?;
                    fs::remove_file(&p).map_err(|e| format!("无法移除旧文件（{}）：{e}", rel.display()))?;
                    applied.push((rel, true));
                }
            }
        }
        Ok(())
    })();

    if let Err(err) = result {
        if let Err(details) = rollback(&args.install_dir, &backup_dir, &applied) {
            return Err(format!("{err}。回滚未完成，已保留备份 {}。{details}", backup_dir.display()));
        }
        let _ = fs::remove_dir_all(&backup_dir);
        return Err(err);
    }

    Ok(Applied { backup_dir, changes: applied })
}

enum Startup {
    Ready,
    Failed(String),
    Unconfirmed(String),
}

fn restart(args: &Args, backup: &Path) -> Startup {
    let child = Command::new(&args.launch_exe)
        .current_dir(&args.install_dir)
        .env("CACER_UPDATE_SESSION", backup.file_name().unwrap_or_default())
        .spawn();
    let mut child = match child {
        Ok(child) => child,
        Err(err) => return Startup::Failed(format!("新版无法启动：{err}")),
    };
    let timeout = Instant::now() + Duration::from_secs(45);
    loop {
        if backup.join("startup-ok").is_file() { return Startup::Ready; }
        match child.try_wait() {
            Ok(Some(_)) => {
                if backup.join("startup-ok").is_file() { return Startup::Ready; }
                return Startup::Failed("新版在界面就绪前退出".into());
            }
            Err(e) => return Startup::Unconfirmed(format!("无法确认新版状态：{e}")),
            Ok(None) => (),
        }
        if Instant::now() >= timeout {
            return Startup::Unconfirmed("新版仍在运行，但界面未确认就绪".into());
        }
        thread::sleep(Duration::from_millis(150));
    }
}

fn run_update(args: &Args, start: impl FnOnce(&Args, &Path) -> Startup) -> Result<(), String> {
    wait_for_unlock(&args.launch_exe, Duration::from_secs(20))?;
    // Re-check after the original manager exited. Hold through commit or rollback.
    let _lock = install_guard::lock_when_idle(&args.data_root)?;
    let applied = apply_patch(args)?;
    let backup = &applied.backup_dir;
    match start(args, backup) {
        Startup::Ready => {
            fs::remove_dir_all(backup).map_err(|e|
                format!("新版已启动，旧版本备份未能清理：{}。{e}", backup.display()))
        }
        Startup::Failed(err) => {
            if let Err(details) = rollback(&args.install_dir, backup, &applied.changes) {
                return Err(format!("{err}。回滚未完成，已保留备份 {}。{details}", backup.display()));
            }
            let _ = fs::remove_dir_all(backup);
            Err(format!("{err}。更新已回滚，可重新打开原版本。"))
        }
        // Never overwrite a still-running application or discard its backup.
        Startup::Unconfirmed(err) => Err(format!("{err}。旧版备份保留在 {}", backup.display())),
    }
}

fn main() {
    let Ok(args) = parse_args() else {
        std::process::exit(2);
    };
    let notice = args.data_root.join("last-update-error.txt");
    if let Err(err) = run_update(&args, restart) {
        let _ = fs::write(&notice, &err);
        let log_path = std::env::temp_dir().join("cacer-updater-error.log");
        let _ = fs::write(&log_path, format!("Hot update failed: {err}\n"));
        std::process::exit(1);
    }
    let _ = fs::remove_file(notice);
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fixture(PathBuf);

    impl Fixture {
        fn new() -> Self {
            let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                .unwrap().as_nanos();
            let root = std::env::temp_dir().join(format!("cacer-patch-{}-{nonce}", std::process::id()));
            fs::create_dir(&root).unwrap();
            Self(root)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn fixture_patch(dir: &Fixture) -> Args {
        let install = &dir.0;
        let core = install.join("resources/core");
        fs::create_dir_all(&core).unwrap();
        fs::write(core.join("old.py"), b"legacy").unwrap();
        fs::write(core.join("cli.py"), b"old cli").unwrap();
        let launch_exe = install.join("cacer-manager.exe");
        fs::write(&launch_exe, b"old manager").unwrap();
        let patch_zip = install.join("demo.zip");
        let mut z = zip::ZipWriter::new(File::create(&patch_zip).unwrap());
        for file in ["cacer-manager.exe", "resources/runtime/manifest.json", "resources/core/cli.py",
                     "resources/core/bootstrap.py", "resources/core/new.py"] {
            z.start_file(file, zip::write::SimpleFileOptions::default()).unwrap();
            z.write_all(b"v2").unwrap();
        }
        drop(z.finish().unwrap());
        let sha256 = Some(format!("{:x}", Sha256::digest(fs::read(&patch_zip).unwrap())));
        Args { install_dir: install.clone(), data_root: install.join("data"), launch_exe, patch_zip, sha256 }
    }

    /// Exercise the exact ZIP about to be released without installing or running either EXE.
    #[test]
    #[ignore = "requires a ZIP built by tools/package_patch.py"]
    fn packaged_patch_upgrades_and_rolls_back() {
        let dir = Fixture::new();
        let mut args = fixture_patch(&dir);
        args.patch_zip = std::env::var_os("CACER_TEST_PATCH").expect("set CACER_TEST_PATCH").into();
        let bytes = fs::read(&args.patch_zip).unwrap();
        args.sha256 = Some(format!("{:x}", Sha256::digest(&bytes)));
        let mut archive = zip::ZipArchive::new(std::io::Cursor::new(bytes)).unwrap();
        let mut names: HashSet<String> = archive.file_names().map(String::from).collect();
        assert_eq!(names.len(), archive.len(), "duplicate archive names");
        for name in ["patch-meta.json", "cacer-updater.exe", "cacer-manager.exe",
                     "resources/runtime/manifest.json", "resources/runtime/requirements.txt"] {
            assert!(names.remove(name), "missing {name}");
            let mut buf = Vec::new();
            archive.by_name(name).unwrap().read_to_end(&mut buf).unwrap();
            assert!(!buf.is_empty(), "empty {name}");
        }
        let read_json = |name: &str, archive: &mut zip::ZipArchive<std::io::Cursor<Vec<u8>>>| -> serde_json::Value {
            serde_json::from_reader(archive.by_name(name).unwrap()).unwrap()
        };
        let meta = read_json("patch-meta.json", &mut archive);
        let manifest = read_json("resources/runtime/manifest.json", &mut archive);
        assert_eq!(meta["version"], env!("CARGO_PKG_VERSION"));
        assert!(meta["engine_id"].as_str().is_some_and(|v| !v.is_empty()));
        assert_eq!(meta["engine_id"], manifest["engine_id"]);

        let core = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../core");
        let mut expected = vec![PathBuf::from("assets/icon.ico"), PathBuf::from("assets/icon.png")];
        for entry in fs::read_dir(&core).unwrap() {
            let item = entry.unwrap();
            if item.path().extension().is_some_and(|e| e == "py") {
                expected.push(item.file_name().into());
            }
        }
        for file in &expected {
            let name = format!("resources/core/{}", file.to_string_lossy().replace('\\', "/"));
            assert!(names.remove(&name), "missing {name}");
        }
        assert!(names.is_empty(), "unexpected package contents {names:?}");
        let engine = dir.0.join("resources/runtime/camoufox/camoufox.exe");
        fs::create_dir_all(engine.parent().unwrap()).unwrap();
        fs::write(&engine, b"existing engine").unwrap();
        fs::create_dir_all(&args.data_root).unwrap();
        let user_file = args.data_root.join("settings.json");
        fs::write(&user_file, b"original settings").unwrap();
        let error = run_update(&args, |_, _| Startup::Failed("startup failed".into())).unwrap_err();
        assert!(error.contains("已回滚"), "{error}");
        assert_eq!(fs::read(&args.launch_exe).unwrap(), b"old manager");
        assert_eq!(fs::read(dir.0.join("resources/core/cli.py")).unwrap(), b"old cli");
        assert_eq!(fs::read(dir.0.join("resources/core/old.py")).unwrap(), b"legacy");
        assert!(!dir.0.join("resources/runtime/manifest.json").exists());
        assert!(!dir.0.join("resources/core/bootstrap.py").exists());
        run_update(&args, |_, _| Startup::Ready).unwrap();
        assert!(!dir.0.join("resources/core/old.py").exists());
        for file in expected {
            assert_eq!(fs::read(dir.0.join("resources/core").join(&file)).unwrap(),
                       fs::read(core.join(&file)).unwrap(), "mismatch for {}", file.display());
        }
        assert_eq!(fs::read(&engine).unwrap(), b"existing engine");
        assert_eq!(fs::read(&user_file).unwrap(), b"original settings");
    }

    #[test]
    fn restart_failure_restores_replaced_removed_and_new_files() {
        let dir = Fixture::new();
        let args = fixture_patch(&dir);
        let err = run_update(&args, |_, path| {
            let journal = fs::read_to_string(path.join("changes.jsonl")).unwrap();
            assert_eq!(journal.lines().count(), 6);
            assert!(journal.contains("old.py"));
            Startup::Failed("模拟启动失败".into())
        }).unwrap_err();
        assert!(err.contains("已回滚"), "{err}");
        assert_eq!(fs::read(&args.launch_exe).unwrap(), b"old manager");
        assert_eq!(fs::read(dir.0.join("resources/core/cli.py")).unwrap(), b"old cli");
        assert_eq!(fs::read(dir.0.join("resources/core/old.py")).unwrap(), b"legacy");
        assert!(!dir.0.join("resources/core/new.py").exists());
        assert!(!dir.0.join("resources/core/bootstrap.py").exists());
    }

    #[test]
    fn backup_waits_for_startup_confirmation() {
        let dir = Fixture::new();
        let args = fixture_patch(&dir);
        let mut kept = PathBuf::new();
        let err = run_update(&args, |_, path| {
            kept = path.to_path_buf();
            Startup::Unconfirmed("模拟超时".into())
        }).unwrap_err();
        assert!(err.contains("备份保留"), "{err}");
        assert_eq!(fs::read(kept.join("cacer-manager.exe")).unwrap(), b"old manager");
        assert_eq!(fs::read(&args.launch_exe).unwrap(), b"v2");
    }

    #[test]
    fn confirmed_start_removes_owned_backup_only() {
        let dir = Fixture::new();
        let args = fixture_patch(&dir);
        let other = dir.0.join(".update-backup-123-456");
        fs::create_dir(&other).unwrap();
        let mut own = PathBuf::new();
        run_update(&args, |_, path| {
            own = path.to_path_buf();
            assert!(path.join("cacer-manager.exe").is_file());
            assert!(install_guard::lock_when_idle(&args.data_root).is_err());
            Startup::Ready
        }).unwrap();
        assert!(!own.exists() && other.is_dir());
        assert_eq!(fs::read(&args.launch_exe).unwrap(), b"v2");
    }

    #[test]
    fn new_runtime_marker_or_modified_patch_blocks_handoff() {
        let dir = Fixture::new();
        let args = fixture_patch(&dir);
        let profile = args.data_root.join("profiles/a");
        fs::create_dir_all(&profile).unwrap();
        let marker = profile.join("runtime.json");
        fs::write(&marker, "busy").unwrap();
        assert!(run_update(&args, |_, _| panic!("no launch")).unwrap_err().contains("未确认退出"));
        fs::remove_file(marker).unwrap();
        fs::write(&args.patch_zip, b"changed").unwrap();
        assert!(run_update(&args, |_, _| panic!("no launch")).unwrap_err().contains("已改变"));
        assert_eq!(fs::read(&args.launch_exe).unwrap(), b"old manager");
    }

    #[test]
    fn replacement_failure_restores_previous_version_and_removes_added_files() {
        let dir = Fixture::new();
        let core = dir.0.join("resources/core");
        fs::create_dir_all(core.join("busy.py")).unwrap();
        fs::write(core.join("old.py"), b"original").unwrap();
        let patch_zip = dir.0.join("demo.zip");
        let mut z = zip::ZipWriter::new(File::create(&patch_zip).unwrap());
        for file in ["cacer-manager.exe", "resources/runtime/manifest.json", "resources/core/cli.py", "resources/core/bootstrap.py"] {
            z.start_file(file, zip::write::SimpleFileOptions::default()).unwrap();
            z.write_all(b"v2").unwrap();
        }
        for file in ["old.py", "new.py", "busy.py"] {
            z.start_file(format!("resources/core/{file}"), zip::write::SimpleFileOptions::default()).unwrap();
            z.write_all(b"version two").unwrap();
        }
        drop(z.finish().unwrap());
        let args = Args { install_dir: dir.0.clone(), patch_zip, launch_exe: dir.0.join("absent.exe"), data_root: dir.0.join("data"), sha256: None };
        assert!(apply_patch(&args).is_err());
        assert_eq!(fs::read(core.join("old.py")).unwrap(), b"original");
        assert!(!core.join("new.py").exists());
        assert!(!core.join("busy.updating").exists());
        assert!(core.join("busy.py").is_dir());
        assert!(!dir.0.join("cacer-manager.exe").exists());
        assert!(!dir.0.join("resources/runtime/manifest.json").exists());
        assert_eq!(fs::read_dir(&dir.0).unwrap().count(), 2);
    }

    #[test]
    fn rollback_reports_incomplete_recovery_and_preserves_backup() {
        let dir = Fixture::new();
        let backup = dir.0.join("backup");
        fs::create_dir(&backup).unwrap();
        fs::write(backup.join("old.py"), b"original").unwrap();
        fs::create_dir(dir.0.join("old.py")).unwrap();
        fs::write(dir.0.join("new.py"), b"new").unwrap();
        let files = vec![(PathBuf::from("new.py"), false), (PathBuf::from("old.py"), true)];
        let err = rollback(&dir.0, &backup, &files).unwrap_err();
        assert!(err.contains("old.py"));
        assert_eq!(fs::read(backup.join("old.py")).unwrap(), b"original");
        assert!(!dir.0.join("new.py").exists());
    }
}

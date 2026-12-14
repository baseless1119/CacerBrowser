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
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

struct Args {
    install_dir: PathBuf,
    patch_zip: PathBuf,
    launch_exe: PathBuf,
}

fn parse_args() -> Result<Args, String> {
    let mut install_dir = None;
    let mut patch_zip = None;
    let mut launch_exe = None;
    let mut iter = std::env::args().skip(1);
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--install-dir" => install_dir = iter.next().map(PathBuf::from),
            "--patch" => patch_zip = iter.next().map(PathBuf::from),
            "--launch" => launch_exe = iter.next().map(PathBuf::from),
            "--pid" => { let _ = iter.next(); }
            _ => {}
        }
    }
    let install_dir = install_dir.ok_or("missing --install-dir")?;
    let patch_zip = patch_zip.ok_or("missing --patch")?;
    let launch_exe = launch_exe.unwrap_or_else(|| install_dir.join("cacer-manager.exe"));
    Ok(Args { install_dir, patch_zip, launch_exe })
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

fn backup_file(install_dir: &Path, backup_dir: &Path, rel: &Path, backed_up: &mut Vec<PathBuf>) -> Result<(), String> {
    let src = install_dir.join(rel);
    if !src.is_file() {
        return Ok(());
    }
    let dst = backup_dir.join(rel);
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("创建备份目录失败：{e}"))?;
    }
    fs::copy(&src, &dst).map_err(|e| format!("备份旧文件失败（{}）：{e}", rel.display()))?;
    backed_up.push(rel.to_path_buf());
    Ok(())
}

fn rollback(install_dir: &Path, backup_dir: &Path, backed_up: &[PathBuf]) {
    for rel in backed_up {
        let src = backup_dir.join(rel);
        let dst = install_dir.join(rel);
        if src.is_file() {
            if let Some(parent) = dst.parent() {
                let _ = fs::create_dir_all(parent);
            }
            let _ = fs::copy(&src, &dst);
        }
    }
}

fn apply_patch(args: &Args) -> Result<(), String> {
    wait_for_unlock(&args.launch_exe, Duration::from_secs(20))?;

    let file = File::open(&args.patch_zip).map_err(|e| format!("无法打开更新补丁包：{e}"))?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("无效的补丁压缩包：{e}"))?;

    // Validate all entries before touching any file on disk.
    let mut entries: Vec<(usize, PathBuf)> = Vec::new();
    let mut new_core_files: HashSet<PathBuf> = HashSet::new();
    for i in 0..archive.len() {
        let entry = archive.by_index(i).map_err(|e| format!("读取补丁条目失败：{e}"))?;
        let raw_name = entry.name().to_string();
        if entry.is_dir() || raw_name == "patch-meta.json" || raw_name == "cacer-updater.exe" {
            continue;
        }
        if !is_allowed_patch_entry(&raw_name) {
            continue;
        }
        let rel = safe_relative_path(&raw_name).ok_or_else(|| format!("补丁包含非法路径：{raw_name}"))?;
        if raw_name.replace('\\', "/").starts_with("resources/core/") {
            new_core_files.insert(rel.clone());
        }
        entries.push((i, rel));
    }
    if entries.is_empty() {
        return Err("补丁包内没有可更新的文件".into());
    }

    let backup_dir = args.install_dir.join(format!(".update-backup-{}", std::process::id()));
    let _ = fs::remove_dir_all(&backup_dir);
    fs::create_dir_all(&backup_dir).map_err(|e| format!("安装目录不可写：{e}"))?;

    let mut backed_up: Vec<PathBuf> = Vec::new();
    let result = (|| -> Result<(), String> {
        for (idx, rel) in &entries {
            backup_file(&args.install_dir, &backup_dir, rel, &mut backed_up)?;
            let mut entry = archive.by_index(*idx).map_err(|e| e.to_string())?;
            let dest = args.install_dir.join(rel);
            if let Some(parent) = dest.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            let tmp = dest.with_extension("updating");
            let mut out = File::create(&tmp).map_err(|e| format!("写入失败（{}）：{e}", rel.display()))?;
            let mut buf = [0u8; 64 * 1024];
            loop {
                let n = entry.read(&mut buf).map_err(|e| e.to_string())?;
                if n == 0 { break; }
                out.write_all(&buf[..n]).map_err(|e| e.to_string())?;
            }
            drop(out);
            if dest.exists() {
                fs::remove_file(&dest).map_err(|e| format!("替换失败（{}）：{e}", rel.display()))?;
            }
            fs::rename(&tmp, &dest).map_err(|e| format!("重命名失败（{}）：{e}", rel.display()))?;
        }

        // Clean up obsolete .py files inside resources/core if any were removed in the new version.
        let core_dir = args.install_dir.join("resources").join("core");
        if core_dir.is_dir() && !new_core_files.is_empty() {
            if let Ok(dir_entries) = fs::read_dir(&core_dir) {
                for item in dir_entries.flatten() {
                    let p = item.path();
                    if p.is_file() && p.extension().and_then(|e| e.to_str()) == Some("py") {
                        let rel = Path::new("resources").join("core").join(item.file_name());
                        if !new_core_files.contains(&rel) {
                            let _ = fs::remove_file(&p);
                        }
                    }
                }
            }
        }
        Ok(())
    })();

    if let Err(err) = result {
        rollback(&args.install_dir, &backup_dir, &backed_up);
        let _ = fs::remove_dir_all(&backup_dir);
        return Err(err);
    }

    let _ = fs::remove_dir_all(&backup_dir);
    Ok(())
}

fn main() {
    let Ok(args) = parse_args() else {
        return;
    };
    if let Err(err) = apply_patch(&args) {
        let log_path = std::env::temp_dir().join("cacer-updater-error.log");
        let _ = fs::write(&log_path, format!("Hot update failed: {err}\n"));
    }
    if args.launch_exe.is_file() {
        let _ = Command::new(&args.launch_exe)
            .current_dir(&args.install_dir)
            .spawn();
    }
}

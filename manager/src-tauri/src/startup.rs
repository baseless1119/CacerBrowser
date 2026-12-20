//! A running process alone does not confirm the updated webview has mounted.
use serde_json::{json, Value};
use std::fs;
use std::path::Path;

fn is_session(name: &str) -> bool {
    name.strip_prefix(".update-backup-").and_then(|tail| tail.split_once('-'))
        .is_some_and(|(pid, stamp)| {
            !pid.is_empty() && !stamp.is_empty() &&
            pid.bytes().chain(stamp.bytes()).all(|ch| ch.is_ascii_digit())
        })
}

fn owned_session(root: &Path, name: &str) -> bool {
    let path = root.join(name);
    is_session(name) && path.join("changes.jsonl").is_file() &&
        root.canonicalize().is_ok_and(|p| path.canonicalize().is_ok_and(|q| p.join(name) == q))
}

pub fn acknowledge(root: &Path, session: &str) -> Result<(), String> {
    if !owned_session(root, session) {
        return Err("无法核实更新备份目录，请重新检查安装".into());
    }
    if !root.join("resources/core/cli.py").is_file() ||
       !root.join("resources/core/bootstrap.py").is_file() ||
       crate::runtime::manifest(root).is_err() {
        return Err("新版资源未通过检查，已保留旧版备份".into());
    }
    let marker = root.join(session).join("startup-ok");
    if marker.is_file() {
        return Ok(());
    }
    match fs::OpenOptions::new().write(true).create_new(true).open(&marker) {
        Ok(file) => file.sync_all().map_err(|e| format!("无法确认新版启动，旧版备份已保留。{e}")),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists && marker.is_file() => Ok(()),
        Err(e) => Err(format!("无法确认新版启动，旧版备份已保留。{e}")),
    }
}

pub fn notice(root: &Path, data: &Path) -> Option<Value> {
    let log = data.join("last-update-error.txt");
    let message = fs::read_to_string(&log).ok();
    let backup = fs::read_dir(root).ok().and_then(|entries| {
        entries.flatten()
            .filter(|e| e.file_name().to_str().is_some_and(|name| is_session(name) && owned_session(root, name)))
            .map(|e| e.path())
            .filter(|p| !p.join("startup-ok").exists())
            .max_by_key(|p| p.metadata().and_then(|m| m.modified()).ok())
    });
    if let Some(dir) = backup {
        return Some(json!({
            "message": message.unwrap_or_else(|| "上次更新未确认完成，已保留变更清单和旧文件。请先核对安装状态，再进行更新。".into()),
            "path": dir,
        }));
    }
    message.map(|detail| {
        // After a completed rollback show the notice once, keep the diagnostic.
        let path = data.join("previous-update-error.txt");
        let diagnostic = if fs::rename(&log, &path).is_ok() { path } else { log };
        json!({ "message": detail, "path": diagnostic })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_valid_incomplete_transactions_are_reported() {
        let root = std::env::temp_dir().join(format!("cacer-startup-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        let dir = root.join(".update-backup-1-123");
        fs::create_dir_all(&dir).unwrap();
        assert!(notice(&root, &root).is_none());
        fs::write(dir.join("changes.jsonl"), "{}").unwrap();
        assert!(acknowledge(&root, "../other").is_err());
        assert!(acknowledge(&root, ".update-backup-1-123").is_err());
        assert_eq!(notice(&root, &root).unwrap()["path"], json!(dir));
        let asset = json!({"sha256": "b".repeat(64), "size": 1, "unpacked_size": 1, "url": "fixture"});
        let manifest = json!({
            "schema": 1, "engine_id": "a".repeat(64), "python_version": "fixture",
            "python": asset, "fonts": asset,
        });
        fs::create_dir_all(root.join("resources/runtime")).unwrap();
        fs::create_dir_all(root.join("resources/core")).unwrap();
        fs::write(root.join("resources/core/cli.py"), "").unwrap();
        fs::write(root.join("resources/core/bootstrap.py"), "").unwrap();
        fs::write(root.join("resources/runtime/manifest.json"), manifest.to_string()).unwrap();
        acknowledge(&root, ".update-backup-1-123").unwrap();
        assert!(dir.join("startup-ok").exists());
        assert!(notice(&root, &root).is_none());
        fs::write(root.join("last-update-error.txt"), "reverted").unwrap();
        assert_eq!(notice(&root, &root).unwrap()["message"], "reverted");
        assert!(notice(&root, &root).is_none());
        fs::remove_dir_all(&root).unwrap();
    }
}

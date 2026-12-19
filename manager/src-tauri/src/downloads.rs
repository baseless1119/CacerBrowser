//! The Python browser helpers and manager share downloads.json. Every writer
//! locks downloads.lock for the entire read/modify/replace, including clearing.
use serde_json::Value;
use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::Path;
use std::time::{Duration, Instant};

fn read(root: &Path) -> Result<Vec<Value>, String> {
    let raw = match fs::read(root.join("downloads.json")) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(vec![]),
        Err(err) => return Err(format!("无法读取下载记录：{err}")),
    };
    let records: Vec<Value> = serde_json::from_slice(&raw)
        .map_err(|_| "下载记录格式异常，已保留原文件")?;
    let mut ids = HashSet::new();
    for item in &records {
        let Some(id) = item["id"].as_str().filter(|id| !id.is_empty()) else {
            return Err("下载记录缺少标识，已保留原文件".into());
        };
        if !ids.insert(id) {
            return Err("下载记录标识重复，已保留原文件".into());
        }
    }
    Ok(records)
}

pub fn list(root: &Path) -> Result<Vec<Value>, String> {
    let mut records = read(root)?;
    for item in &mut records {
        let exists = item["path"].as_str().filter(|p| !p.is_empty())
            .is_some_and(|p| Path::new(p).is_file());
        item["exists"] = Value::Bool(exists);
        if !item["size"].is_u64() {
            item["size"] = Value::Null;
        }
        for field in ["filename", "path", "directory", "identity_name", "identity_id", "at", "status"] {
            if !item[field].is_string() {
                item[field] = Value::String(String::new());
            }
        }
    }
    Ok(records)
}

pub fn clear(root: &Path, ids: Vec<String>) -> Result<usize, String> {
    let requested: HashSet<_> = ids.into_iter().collect();
    if requested.is_empty() {
        return Ok(0);
    }
    fs::create_dir_all(root).map_err(|e| format!("无法访问下载记录：{e}"))?;
    let lock = File::options().create(true).truncate(false).read(true).write(true)
        .open(root.join("downloads.lock")).map_err(|e| format!("无法锁定下载记录：{e}"))?;
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        match lock.try_lock() {
            Ok(()) => break,
            Err(fs::TryLockError::WouldBlock) if Instant::now() < deadline => {
                std::thread::sleep(Duration::from_millis(40));
            }
            Err(err) => return Err(format!("下载记录正被占用，请重试。{err}")),
        }
    }
    let mut records = read(root)?;
    let previous = records.len();
    // A file may have finished downloading while the confirmation was open.
    records.retain(|item| !requested.contains(item["id"].as_str().unwrap_or_default()));
    let removed = previous - records.len();
    if removed > 0 {
        let temp = root.join(format!(".downloads-{}.tmp", std::process::id()));
        let mut f = File::options().create(true).write(true).truncate(true)
            .open(&temp).map_err(|e| format!("无法写入下载记录：{e}"))?;
        let commit = (|| -> io::Result<()> {
            f.write_all(&serde_json::to_vec_pretty(&records)?)?;
            f.sync_all()?;
            drop(f);
            fs::rename(&temp, root.join("downloads.json"))
        })();
        if let Err(err) = commit {
            let _ = fs::remove_file(temp);
            return Err(format!("清空失败，已保留原下载记录：{err}"));
        }
    }
    Ok(removed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runtime::test_support::TestDir;

    #[test]
    #[ignore = "requires Python with the application dependencies"]
    fn cross_language_locks_protect_updates_and_downloads() {
        use std::io::{BufRead, BufReader};
        use std::process::{Command, Stdio};

        let temp = TestDir::new();
        let root = temp.0.join("data");
        let guard = crate::install_guard::lock_when_idle(&root).unwrap();
        fs::write(root.join("downloads.json"), r#"[{"id":"before"}]"#).unwrap();
        let python = std::env::var_os("CACER_TEST_PYTHON").unwrap_or_else(|| "python".into());
        let mut child = Command::new(python)
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .args(["-B", "-u", "-c", r#"
from pathlib import Path
import json, sys
from core.fsutil import file_lock, write_text_atomic
root = Path(sys.argv[1])
gate = root / ".shadowfox.lock"
try:
    with file_lock(gate, timeout=0):
        raise RuntimeError("manager held the lock but Python also entered")
except TimeoutError:
    print("blocked by manager")
input()
with file_lock(gate, timeout=2), file_lock(root / "downloads.lock", timeout=2):
    log = root / "downloads.json"
    records = json.loads(log.read_bytes())
    print("python owns both")
    input()
    records.append({"id": "after"})
    write_text_atomic(log, json.dumps(records))
"#])
            .arg(&root)
            .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
        let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
        let mut input = child.stdin.take().unwrap();
        assert_eq!(lines.next().unwrap().unwrap(), "blocked by manager");
        drop(guard);
        writeln!(input).unwrap();
        assert_eq!(lines.next().unwrap().unwrap(), "python owns both");
        assert!(crate::install_guard::lock_when_idle(&root).is_err());
        let log_lock = File::options().read(true).write(true).open(root.join("downloads.lock")).unwrap();
        assert!(matches!(log_lock.try_lock(), Err(fs::TryLockError::WouldBlock)));
        drop(log_lock);
        std::thread::scope(|scope| {
            let pending = scope.spawn(|| clear(&root, vec!["before".into()]));
            writeln!(input).unwrap();
            assert!(child.wait().unwrap().success());
            assert_eq!(pending.join().unwrap().unwrap(), 1);
        });
        assert!(crate::install_guard::lock_when_idle(&root).is_ok());
        let records = list(&root).unwrap();
        assert_eq!(records.len(), 1);
        assert_eq!(records[0]["id"], "after");
    }

    #[test]
    fn clear_keeps_new_records_and_never_deletes_files() {
        let dir = TestDir::new();
        let root = &dir.0;
        let path = root.join("kept.pdf");
        fs::write(&path, b"ok").unwrap();
        let rows = serde_json::json!([{"id": "after"}, {"id": "before", "path": path}]);
        fs::write(root.join("downloads.json"), rows.to_string()).unwrap();
        assert_eq!(clear(root, vec!["before".into()]).unwrap(), 1);
        assert_eq!(clear(root, vec!["before".into()]).unwrap(), 0);
        assert_eq!(list(root).unwrap()[0]["id"], "after");
        assert_eq!(fs::read(path).unwrap(), b"ok");
    }

    #[test]
    fn unreadable_records_are_not_treated_as_an_empty_list() {
        let dir = TestDir::new();
        let log = dir.0.join("downloads.json");
        for broken in ["{", "{}", "[null]", r#"[{"id":"x"},{"id":"x"}]"#] {
            fs::write(&log, broken).unwrap();
            assert!(list(&dir.0).is_err());
            assert!(clear(&dir.0, vec!["x".into()]).is_err());
            assert_eq!(fs::read_to_string(&log).unwrap(), broken);
        }
    }
}

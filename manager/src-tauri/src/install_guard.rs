//! Shared by the manager and the independent patcher. The Python CLI's
//! mutation lock covers byte 0 of this very same file (flock on Unix).
use std::fs::{self, File, OpenOptions};
use std::path::Path;

pub fn lock_when_idle(data: &Path) -> Result<File, String> {
    fs::create_dir_all(data).map_err(|e| format!("无法访问数据目录，已暂停更新。{e}"))?;
    let lock = OpenOptions::new()
        .create(true).truncate(false).read(true).write(true)
        .open(data.join(".shadowfox.lock"))
        .map_err(|e| format!("无法核对环境锁，已暂停更新。{e}"))?;
    lock.try_lock().map_err(|_| "另一项操作仍在进行，请稍后重新安装更新")?;
    check_idle_profiles(&data.join("profiles"))?;
    Ok(lock)
}

pub fn check_idle_profiles(profiles: &Path) -> Result<(), String> {
    let entries = match fs::read_dir(profiles) {
        Ok(entries) => entries,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(err) => return Err(format!("无法检查环境目录，已暂停更新。{err}")),
    };
    for entry in entries {
        let path = entry.map_err(|err| format!("无法检查环境目录，已暂停更新。{err}"))?.path();
        if !path.metadata().map_err(|err| format!("无法读取环境信息，已暂停更新。{err}"))?.is_dir() {
            continue;
        }
        if path.join("runtime.json").try_exists()
            .map_err(|err| format!("无法核对运行状态，已暂停更新。{err}"))? {
            return Err("仍有环境未确认退出。请刷新列表、停止运行中的环境后再更新。".into());
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            let parent = path.join("profile").join("parent.lock");
            match OpenOptions::new().read(true).share_mode(0).open(parent) {
                Ok(_) => (),
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => (),
                Err(_) => return Err("仍有浏览器占用资料目录或无法核实占用情况。请关闭窗口后重试。".into()),
            }
        }
    }
    Ok(())
}

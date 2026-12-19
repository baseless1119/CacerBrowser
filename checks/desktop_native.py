"""Run a hidden Tauri/WebView2 integration check using disposable application data.

With the UI already built, run in an isolated PowerShell test process:
    . ./checks/test-environment.ps1
    python -B checks/desktop_native.py manager/dist

Only the test copy gets report and close-request commands. The update check is
disabled there. No real browser engine, file picker, downloads or installer
are started. The test executable refuses to start in the project itself.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / "manager/src-tauri"
REPORT = """
#[tauri::command]
async fn qa_close(window: tauri::Window) -> Result<(), String> {
    window.close().map_err(|err| err.to_string())
}

#[tauri::command]
fn qa_report(app: tauri::AppHandle, result: serde_json::Value) {
    std::fs::write(project_root().join("qa-report.tmp"),
        serde_json::to_vec_pretty(&result).unwrap()).unwrap();
    std::fs::rename(project_root().join("qa-report.tmp"), project_root().join("qa-report.json")).unwrap();
    app.exit(0);
}
"""
CHECK_ROOT = """
    let expected = PathBuf::from(std::env::var_os("CACER_QA_HOME").expect("test-only build"));
    assert!(expected.join("qa-fixture").is_file());
    assert_eq!(project_root().canonicalize().unwrap(), expected.canonicalize().unwrap());
    let data = expected.parent().unwrap().join("LOCALAPPDATA/Cacer/data").canonicalize().unwrap();
    assert_eq!(storage_root(&project_root()).canonicalize().unwrap(), data);
    std::thread::spawn(|| {
        std::thread::sleep(std::time::Duration::from_secs(85));
        std::process::exit(3);
    });
"""


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def prepare_crate(base, dist):
    crate = base / "src-tauri"
    crate.mkdir()
    for file in ("build.rs", "Cargo.toml", "Cargo.lock"):
        shutil.copy2(CRATE / file, crate / file)
    for folder in ("src", "capabilities", "icons"):
        shutil.copytree(CRATE / folder, crate / folder)
    config = json.loads((CRATE / "tauri.conf.json").read_bytes())
    config["identifier"] = "org.shadowfox.manager.tests"
    config["app"]["windows"][0].update(visible=False, width=980, height=620)
    config["build"] = {"frontendDist": "../dist"}
    config["bundle"] = {"active": False, "icon": ["icons/icon.ico", "icons/icon.png"]}
    write_json(crate / "tauri.conf.json", config)

    target = crate / "src/lib.rs"
    code = target.read_text(encoding="utf-8")
    for anchor, change in (
        ("pub fn run() {", "pub fn run() {" + CHECK_ROOT),
        ("tauri::generate_handler![", "tauri::generate_handler![qa_report,qa_close,"),
        ("async fn check_update() -> Result<update::UpdateInfo, String> {",
         'async fn check_update() -> Result<update::UpdateInfo, String> {\n'
         '    if std::env::var_os("CACER_QA_HOME").is_some() { return Err("offline fixture".into()); }'),
    ):
        if code.count(anchor) != 1:
            raise RuntimeError(f"Test harness needs updating for {anchor}")
        code = code.replace(anchor, change)
    target.write_text(code + REPORT, encoding="utf-8")
    main = crate / "src/main.rs"
    main.write_text(main.read_text(encoding="utf-8").replace(
        '#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]',
        '#![windows_subsystem = "windows"]'), encoding="utf-8")
    assets = base / "dist"
    shutil.copytree(dist, assets)
    index = assets / "index.html"
    page = index.read_text(encoding="utf-8")
    if "</body>" not in page:
        raise ValueError("Cannot find the Vite HTML entry")
    index.write_text(page.replace("</body>", '<script src="/native-check.js"></script></body>'), encoding="utf-8")
    shutil.copy2(Path(__file__).with_suffix(".js"), assets / "native-check.js")
    return crate


def prepare_fixture(home, data):
    sys.path.insert(0, str(ROOT))
    from checks.test_operations import make_identity

    home.mkdir()
    (home / "qa-fixture").touch()
    cache = data.parent / "runtime-cache"
    cache.mkdir(parents=True)
    (cache / "python-path.txt").write_text(sys.executable, encoding="utf-8")
    write_json(cache / "download-settings.json", dict(proxy="", mirror="https://example.invalid/saved"))
    resources = home / "resources"
    (resources / "runtime/camoufox").mkdir(parents=True)
    (resources / "runtime/camoufox/camoufox.exe").touch()
    asset = dict(size=1, unpacked_size=1, url="fixture", sha256="b" * 64)
    write_json(resources / "runtime/manifest.json", dict(
        schema=1, engine_id="a" * 64, python_version=sys.version.split()[0], python=asset, fonts=asset))
    shutil.copy2(ROOT / "requirements-runtime.txt", resources / "runtime/requirements.txt")
    (resources / "core/assets").mkdir(parents=True)
    for icon in ("icon.png", "icon.ico"):
        shutil.copy2(ROOT / "core/assets" / icon, resources / "core/assets" / icon)
    for path in (ROOT / "core").glob("*.py"):
        shutil.copy2(path, resources / "core" / path.name)
    env = make_identity()
    env.name = "界面核对样本"
    env.save(data / "profiles")
    profile = data / "profiles" / env.id / "profile"
    profile.mkdir()
    (profile / "demo.txt").write_bytes(b"preserved")
    item = home / "saved.txt"
    item.write_bytes(b"saved")
    write_json(data / "downloads.json", [
        dict(id=f"item-{i}", filename=("长文件名" * 50 if i == 1 else str(i)) + ".txt",
             directory=str(home), path=str(item), size=5, at="2026-12-19 12:00:00",
             identity_name=env.name, identity_id=env.id, status="completed")
        for i in range(200)
    ])


def test_handoff(home, data, target, env):
    """Only patch a disposable fixture using binaries built by this test."""
    from tools.package_patch import build_patch

    base = home.parent
    release = base / "release"
    release.mkdir()
    updater = release / "cacer-updater.exe"
    manager = release / "cacer-manager.exe"
    shutil.copy2(target / "debug/cacer-updater.exe", updater)
    version = json.loads((CRATE / "tauri.conf.json").read_bytes())["version"]
    resources = base / "resources"
    shutil.copytree(home / "resources", resources)
    original = home / "cacer-manager.exe"
    original.write_bytes(b"old manager")
    (home / "resources/core/obsolete.py").write_bytes(b"obsolete")
    (home / "resources/core/cli.py").write_bytes(b"old cli")

    def run_patch():
        archive = build_patch(version, resources, release, base / "patches")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        return subprocess.run([
            str(updater), "--install-dir", str(home), "--data-root", str(data),
            "--patch", str(archive), "--sha256", digest, "--launch", str(original),
        ], env=env, cwd=base, timeout=75, creationflags=subprocess.CREATE_NO_WINDOW)

    manager.write_bytes(b"invalid test executable")
    failed = run_patch()
    assert failed.returncode == 1
    assert original.read_bytes() == b"old manager"
    assert (home / "resources/core/cli.py").read_bytes() == b"old cli"
    assert (home / "resources/core/obsolete.py").read_bytes() == b"obsolete"
    assert "已回滚" in (data / "last-update-error.txt").read_text(encoding="utf-8")
    print("PASS native updater rollback on restart failure")
    shutil.copy2(target / "debug/shadowfox-manager.exe", manager)
    run_patch().check_returncode()
    assert not list(home.glob(".update-backup-*"))
    assert not (home / "resources/core/obsolete.py").exists()
    assert not (data / "last-update-error.txt").exists()
    deadline = time.monotonic() + 90
    while not (home / "qa-report.json").is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError("Updated manager did not report test results")
        time.sleep(0.1)
    print("PASS native updater and manager startup acknowledgment")


def main():
    if not __debug__:
        raise RuntimeError("Native checks require Python assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("--target-dir", type=Path, help="Dedicated Cargo test cache")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--with-updater", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise RuntimeError("This smoke test targets WebView2 on Windows")
    base = Path(tempfile.mkdtemp(prefix="native-")).resolve()
    home = base / "fixture"
    env = os.environ.copy()
    for name in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "WEBVIEW2_USER_DATA_FOLDER"):
        directory = base / name
        directory.mkdir()
        env[name] = str(directory)
    for name in ("CACER_ENGINE_DIR", "CAMOUFOX_INSTALL_DIR", "CACER_UPDATE_SESSION", "TAURI_CONFIG"):
        env.pop(name, None)
    env.update(CACER_QA_HOME=str(home), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--disable-background-networking --disable-sync --no-first-run")
    data = base / "LOCALAPPDATA/Cacer/data"
    prepare_fixture(home, data)
    crate = prepare_crate(base, args.dist.resolve())
    target = args.target_dir.resolve() if args.target_dir else base / "target"
    if target == (CRATE / "target").resolve():
        raise ValueError("Use a separate target directory for the temporary test build")
    subprocess.run([
        "cargo", "build", "--locked", "--features", "tauri/custom-protocol",
        "--bins", "--target-dir", str(target),
        "--config", "profile.dev.debug=0", *(["--offline"] if args.offline else []),
    ], cwd=crate, env=env, check=True)
    if args.with_updater:
        test_handoff(home, data, target, env)
    else:
        executable = home / "native-test.exe"
        shutil.copy2(target / "debug/shadowfox-manager.exe", executable)
        subprocess.run([str(executable)], env=env, cwd=home, timeout=90, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    result = json.loads((home / "qa-report.json").read_bytes())
    print(json.dumps(result, ensure_ascii=False))
    assert result["ok"], result
    assert (home / "saved.txt").read_bytes() == b"saved"
    assert (data / "profiles/environment1/profile/demo.txt").read_bytes() == b"preserved"
    assert len(json.loads((data / "downloads.json").read_bytes())) == 199
    assert not any((data / "trash").iterdir())
    assert json.loads((data.parent / "runtime-cache/download-settings.json").read_bytes()) == {
        "proxy": "", "mirror": "https://example.invalid/saved",
    }
    print("PASS native Tauri IPC, WebView2 and Python")


if __name__ == "__main__":
    main()

"""Package the lightweight Windows incremental hot-update patch archive."""

from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path


def build_patch(version: str, resources_dir: Path, release_dir: Path, out_dir: Path) -> Path:
    manifest = json.loads((resources_dir / "runtime" / "manifest.json").read_text(encoding="utf-8"))
    engine_id = manifest["engine_id"]
    patch_name = f"Cacer_{version}_windows_x64-e{engine_id[:12]}-patch.zip"
    out_dir.mkdir(parents=True, exist_ok=True)
    patch_path = out_dir / patch_name

    core_dir = resources_dir / "core"
    with zipfile.ZipFile(patch_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("patch-meta.json", json.dumps({"version": version, "engine_id": engine_id}, indent=2))
        zf.write(release_dir / "cacer-manager.exe", "cacer-manager.exe")
        zf.write(release_dir / "cacer-updater.exe", "cacer-updater.exe")
        for path in sorted(core_dir.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                zf.write(path, f"resources/core/{path.relative_to(core_dir).as_posix()}")
        for fname in ("manifest.json", "requirements.txt"):
            runtime_file = resources_dir / "runtime" / fname
            if runtime_file.is_file():
                zf.write(runtime_file, f"resources/runtime/{fname}")

    return patch_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Package Cacer incremental hot-update patch")
    parser.add_argument("--version", required=True, help="Release version (e.g. 0.1.20)")
    parser.add_argument(
        "--resources",
        type=Path,
        default=Path("manager/src-tauri/resources"),
        help="Path to assembled Tauri resources directory",
    )
    parser.add_argument(
        "--release-dir",
        type=Path,
        default=Path("manager/src-tauri/target/x86_64-pc-windows-msvc/release"),
        help="Path to Cargo release target directory",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("release-assets"),
        help="Output directory for the patch archive",
    )
    args = parser.parse_args()

    patch_path = build_patch(args.version, args.resources, args.release_dir, args.out_dir)
    print("Created incremental patch:", patch_path, patch_path.stat().st_size)


if __name__ == "__main__":
    main()

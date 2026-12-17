"""Safe one-command release helper for Cacer.

Workflow:
  1. Verify clean git tree on `main` and pull latest changes (`git pull --rebase`).
  2. Run local pre-flight checks (TypeScript, Python pytest, Rust unit tests).
  3. Bump version consistently across tauri.conf.json, package.json, package-lock.json,
     Cargo.toml, and Cargo.lock (if needed), then commit.
  4. Push `main` FIRST, then create and push tag `vX.Y.Z` on the exact pushed HEAD.

This prevents stale tags pointing to pre-rebase commits and catches build/test errors
before triggering the Windows Release workflow.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^v?((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$")


def run(cmd: list[str], *, cwd: Path = ROOT, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    print(f"+ {' '.join(cmd)}")
    return subprocess.run(
        cmd,
        cwd=cwd,
        check=check,
        text=True,
        capture_output=capture,
    )


def update_version_files(version: str) -> bool:
    changed = False

    tauri_conf = ROOT / "manager/src-tauri/tauri.conf.json"
    data = json.loads(tauri_conf.read_text(encoding="utf-8"))
    if data.get("version") != version:
        data["version"] = version
        tauri_conf.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        changed = True

    for rel in ("manager/package.json", "manager/package-lock.json"):
        path = ROOT / rel
        pkg = json.loads(path.read_text(encoding="utf-8"))
        file_changed = False
        if pkg.get("version") != version:
            pkg["version"] = version
            file_changed = True
        if "packages" in pkg and "" in pkg["packages"] and pkg["packages"][""].get("version") != version:
            pkg["packages"][""]["version"] = version
            file_changed = True
        if file_changed:
            path.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")
            changed = True

    pattern = re.compile(r'(name = "shadowfox-manager"\r?\nversion = ")[^"]+(")')
    for rel in ("manager/src-tauri/Cargo.toml", "manager/src-tauri/Cargo.lock"):
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        updated, count = pattern.subn(lambda m: m.group(1) + version + m.group(2), text)
        if count != 1:
            raise SystemExit(f"Cannot locate shadowfox-manager version in {rel}")
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            changed = True

    return changed


def run_preflight_checks() -> None:
    npm = shutil.which("npm")
    if npm:
        run([npm, "--prefix", "manager", "exec", "--", "tsc", "--noEmit", "--project", "manager/tsconfig.json"])
    else:
        print("Warning: npm not found, skipping TypeScript check.")

    pytest_check = subprocess.run([sys.executable, "-m", "pytest", "--version"], capture_output=True)
    if pytest_check.returncode == 0:
        run([sys.executable, "-m", "pytest", "checks", "-q", "-p", "no:cacheprovider"])
    else:
        print("Warning: pytest not installed in current Python, skipping backend checks.")

    cargo = shutil.which("cargo")
    if cargo:
        created_dirs: list[Path] = []
        res_root = ROOT / "manager/src-tauri/resources"
        existed_root = res_root.exists()
        for sub in ("core", "runtime"):
            d = res_root / sub
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                created_dirs.append(d)
        try:
            run([cargo, "test", "--manifest-path", "manager/src-tauri/Cargo.toml", "--lib", "--", "--test-threads=1"])
        finally:
            if created_dirs and not existed_root:
                shutil.rmtree(res_root, ignore_errors=True)
    else:
        print("Warning: cargo not found, skipping Rust unit tests.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely sync main, verify, bump version, push, and tag a Cacer release")
    parser.add_argument("version", help="Release version, e.g. 0.1.22 or v0.1.22")
    parser.add_argument("--skip-checks", action="store_true", help="Skip local TypeScript/Python/Rust pre-flight checks")
    parser.add_argument("--force-tag", action="store_true", help="Overwrite an existing tag if it already exists")
    parser.add_argument("--dry-run", action="store_true", help="Run checks and show actions without committing or pushing")
    args = parser.parse_args()

    match = SEMVER_RE.fullmatch(args.version.strip())
    if not match:
        raise SystemExit("Version must use MAJOR.MINOR.PATCH (or vMAJOR.MINOR.PATCH), e.g. 0.1.22")
    version = match.group(1)
    tag = f"v{version}"

    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture=True).stdout.strip()
    if branch != "main":
        raise SystemExit(f"Must release from 'main' (currently on '{branch}').")

    status = run(["git", "status", "--porcelain"], capture=True).stdout.strip()
    if status:
        raise SystemExit("Working tree is not clean. Commit or stash your changes before releasing.")

    # Always sync with origin/main BEFORE bumping or tagging.
    run(["git", "pull", "--rebase", "origin", "main"])

    if not args.skip_checks:
        run_preflight_checks()

    if args.dry_run:
        print(f"Dry run complete. Ready to release {tag} from current main.")
        return

    if update_version_files(version):
        run([
            "git",
            "add",
            "manager/src-tauri/tauri.conf.json",
            "manager/package.json",
            "manager/package-lock.json",
            "manager/src-tauri/Cargo.toml",
            "manager/src-tauri/Cargo.lock",
        ])
        run(["git", "commit", "-m", f"chore(release): prepare {tag}"])

    # Push main BEFORE tagging so the tag always points to a pushed main commit.
    run(["git", "push", "origin", "main"])

    tag_cmd = ["git", "tag", "-f", tag] if args.force_tag else ["git", "tag", tag]
    push_tag_cmd = ["git", "push", "-f", "origin", tag] if args.force_tag else ["git", "push", "origin", tag]
    run(tag_cmd)
    run(push_tag_cmd)

    head = run(["git", "rev-parse", "--short", "HEAD"], capture=True).stdout.strip()
    print(f"\nReleased {tag} at {head}. Monitor the build in GitHub Actions.")


if __name__ == "__main__":
    main()

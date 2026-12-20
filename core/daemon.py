"""Shared single-process Playwright/Camoufox daemon (browser multiplexer).

Instead of spawning N Python processes + N Playwright node.exe driver processes
for N running browsers (~80-150 MB of overhead EACH), one detached daemon owns
a single asyncio loop and a single Playwright driver while launching every
identity as its own isolated camoufox.exe OS process tree with its own
CAMOU_CONFIG_*, user_data_dir, and proxy listener.

When the last browser closes and no launch is in flight, the daemon shuts down
cleanly and removes `.daemon.json` so zero background processes linger and
updates/uninstalls are never blocked.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional, Set

from .fsutil import file_lock, write_text_atomic
from .identity import Identity
from .instances import _kill_tree, _pid_alive, _process_children, _process_start_time, read_marker
from .launcher import build_launch_options, host_downloads_dir
from .proxy import acquire_mihomo, data_root, release_mihomo

DAEMON_FILE = ".daemon.json"
HIBERNATED_FILE = "hibernated-tabs.json"
MAX_HIBERNATED_TABS = 20


def daemon_state_path(profiles_dir: Path) -> Path:
    return data_root(profiles_dir) / DAEMON_FILE


def hibernated_path(profiles_dir: Path, identity_id: str) -> Path:
    return Path(profiles_dir) / identity_id / HIBERNATED_FILE


def read_hibernated_tabs(profiles_dir: Path, identity_id: str) -> List[str]:
    path = hibernated_path(profiles_dir, identity_id)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        urls = data.get("urls")
    elif isinstance(data, list):
        urls = data
    else:
        return []
    if not isinstance(urls, list):
        return []
    return [
        str(u)
        for u in urls[:MAX_HIBERNATED_TABS]
        if isinstance(u, str) and (u.startswith("http://") or u.startswith("https://"))
    ]


def save_hibernated_tabs(profiles_dir: Path, identity_id: str, urls: List[str]) -> int:
    clean = []
    for u in urls:
        if isinstance(u, str) and (u.startswith("http://") or u.startswith("https://")):
            if u not in clean:
                clean.append(u)
        if len(clean) >= MAX_HIBERNATED_TABS:
            break
    path = hibernated_path(profiles_dir, identity_id)
    write_text_atomic(path, json.dumps({
        "urls": clean,
        "hibernated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }, ensure_ascii=False, indent=2))
    return len(clean)


def clear_hibernated_tabs(profiles_dir: Path, identity_id: str) -> None:
    try:
        hibernated_path(profiles_dir, identity_id).unlink(missing_ok=True)
    except OSError:
        pass


def load_daemon_state(profiles_dir: Path) -> Optional[Dict[str, Any]]:
    path = daemon_state_path(profiles_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not (type(data.get("port")) is int and data["port"] > 0 and isinstance(data.get("token"), str)):
        return None
    pid = int(data.get("pid") or 0)
    if pid <= 0 or _pid_alive(pid) is False:
        return None
    created = data.get("created")
    if os.name == "nt" and created is not None:
        live_created = _process_start_time(pid)
        if live_created is not None and live_created != created:
            return None
    return data


def daemon_rpc(profiles_dir: Path, payload: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
    """Send an authenticated JSON command to the local daemon over raw loopback TCP."""
    state = load_daemon_state(profiles_dir)
    if not state:
        raise ConnectionError("守护进程未运行")
    msg = dict(payload)
    msg["token"] = state["token"]
    raw = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    with socket.create_connection(("127.0.0.1", int(state["port"])), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(raw)
        chunks: List[bytes] = []
        while True:
            part = sock.recv(65536)
            if not part:
                break
            chunks.append(part)
            if b"\n" in part:
                break
    line = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
    if not line:
        raise ConnectionError("守护进程未返回响应")
    result = json.loads(line)
    if not isinstance(result, dict):
        raise ConnectionError("守护进程响应格式无效")
    return result


def ensure_daemon(profiles_dir: Path, timeout: float = 12.0) -> Dict[str, Any]:
    """Ensure the shared daemon is running; spawn one detached if needed."""
    root = data_root(profiles_dir)
    lock_path = root / ".daemon.lock"
    with file_lock(lock_path, timeout=15.0):
        existing = load_daemon_state(profiles_dir)
        if existing:
            try:
                pong = daemon_rpc(profiles_dir, {"action": "ping"}, timeout=2.0)
                if pong.get("ok"):
                    return existing
            except Exception:
                pass
        helper_python = sys.executable
        if os.name == "nt":
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            if pythonw.is_file():
                helper_python = str(pythonw)
        log_path = root / "daemon.log"
        root.mkdir(parents=True, exist_ok=True)
        spawn_nonce = uuid.uuid4().hex
        with log_path.open("wb") as log_file:
            proc = subprocess.Popen(
                [helper_python, str(Path(__file__).with_name("bootstrap.py")),
                 "--profiles", str(profiles_dir), "_daemon"],
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                cwd=str(Path(__file__).resolve().parent.parent),
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "CACER_DAEMON_NONCE": spawn_nonce},
                stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
        if not isinstance(proc, subprocess.Popen):
            raise RuntimeError("测试桩环境不使用守护进程")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"守护进程启动失败（退出码 {proc.returncode}）")
            state = load_daemon_state(profiles_dir)
            if state and (state.get("nonce") == spawn_nonce or int(state.get("pid") or 0) == proc.pid):
                try:
                    pong = daemon_rpc(profiles_dir, {"action": "ping"}, timeout=2.0)
                    if pong.get("ok"):
                        return state
                except Exception:
                    pass
            time.sleep(0.1)
        try:
            proc.terminate()
        except Exception:
            pass
        raise RuntimeError("守护进程启动超时")


def _all_descendants(root_pid: int, children_map: Dict[int, List[int]]) -> Set[int]:
    result: Set[int] = set()
    stack = list(children_map.get(root_pid, []))
    while stack:
        cur = stack.pop()
        if cur in result:
            continue
        result.add(cur)
        stack.extend(children_map.get(cur, []))
    return result


class _Session:
    def __init__(
        self,
        identity_id: str,
        request_id: str,
        context: Any,
        mihomo: Any,
        browser_pid: int,
        browser_created: Optional[int],
    ):
        self.identity_id = identity_id
        self.request_id = request_id
        self.context = context
        self.mihomo = mihomo
        self.browser_pid = browser_pid
        self.browser_created = browser_created
        self.closed = asyncio.Event()
        self.stop_event_name = "closed"
        self.hibernated = False
        self.bg_tasks: Set[asyncio.Task] = set()


class BrowserDaemon:
    def __init__(self, profiles_dir: Path):
        self.profiles_dir = profiles_dir.resolve()
        self.root = data_root(self.profiles_dir)
        self.token = uuid.uuid4().hex
        self.pid = os.getpid()
        self.created = _process_start_time(self.pid)
        self.sessions: Dict[str, _Session] = {}
        self.pending_launches = 0
        self.spawn_lock = asyncio.Lock()
        self.shutdown_event = asyncio.Event()
        self.idle_task: Optional[asyncio.Task] = None
        self.playwright: Any = None
        self.driver_pid = 0
        self.server: Optional[asyncio.AbstractServer] = None

    def _schedule_idle_check(self, delay: float = 2.0) -> None:
        if self.idle_task and not self.idle_task.done():
            self.idle_task.cancel()
        if not self.sessions and self.pending_launches == 0:
            self.idle_task = asyncio.create_task(self._idle_exit(delay))

    async def _idle_exit(self, delay: float = 2.0) -> None:
        try:
            await asyncio.sleep(delay)
            if not self.sessions and self.pending_launches == 0:
                self.shutdown_event.set()
        except asyncio.CancelledError:
            pass

    def _write_runtime_stage(self, identity_id: str, request_id: str, updates: Dict[str, Any]) -> None:
        from .cli import _marker_guard, _write_runtime
        with _marker_guard(self.profiles_dir, identity_id):
            path = self.profiles_dir / identity_id / "runtime.json"
            current = read_marker(path)
            if not current or current.get("request_id") != request_id:
                raise RuntimeError("启动请求已被取消或替换")
            if current.get("stop_requested"):
                raise RuntimeError("已收到停止请求")
            current.update(updates)
            _write_runtime(self.profiles_dir, identity_id, current)

    def _finish_session_record(self, session: _Session, event: str) -> None:
        from .cli import _marker_guard, _release_proxy, record_history
        path = self.profiles_dir / session.identity_id / "runtime.json"
        try:
            with _marker_guard(self.profiles_dir, session.identity_id):
                current = read_marker(path)
                if current and current.get("request_id") == session.request_id:
                    _release_proxy(self.profiles_dir, session.identity_id, current)
                    path.unlink(missing_ok=True)
                    record_history(self.profiles_dir, session.identity_id, event)
        except Exception:
            if session.mihomo is not None:
                try:
                    release_mihomo(self.profiles_dir, session.identity_id, session.mihomo.source)
                except Exception:
                    pass

    async def _attach_downloads(self, session: _Session, identity_name: str, downloads_dir: Path) -> None:
        from .cli import _DOWNLOAD_TOAST_JS, _record_download, _unique_download_path

        downloads_dir.mkdir(parents=True, exist_ok=True)
        attached: Set[int] = set()

        async def _toast(page, filename: str, directory: str, state: str) -> None:
            try:
                await page.evaluate(_DOWNLOAD_TOAST_JS, {"filename": filename, "dir": directory, "state": state})
            except Exception:
                pass

        async def _save_async(download, page) -> None:
            suggested = getattr(download, "suggested_filename", "") or "download"
            await _toast(page, suggested, str(downloads_dir), "started")
            try:
                with tempfile.TemporaryDirectory(prefix=".cacer-download-", dir=downloads_dir, ignore_cleanup_errors=True) as staging:
                    staged = Path(staging) / "partial"
                    await download.save_as(str(staged))
                    target: Optional[Path] = None
                    for _ in range(1000):
                        cand = _unique_download_path(downloads_dir, suggested)
                        try:
                            if os.name == "nt":
                                staged.rename(cand)
                            else:
                                os.link(staged, cand)
                            target = cand
                            break
                        except FileExistsError:
                            continue
                    if target is None:
                        raise FileExistsError("无法分配新的下载文件名")
            except Exception:
                _record_download(
                    self.profiles_dir,
                    filename=suggested, path="", directory=str(downloads_dir),
                    size=0, identity_id=session.identity_id, identity_name=identity_name,
                    status="failed",
                )
                await _toast(page, suggested, str(downloads_dir), "failed")
                return
            try:
                await download.delete()
            except Exception:
                pass
            try:
                size = target.stat().st_size
            except OSError:
                size = None
            _record_download(
                self.profiles_dir,
                filename=target.name, path=str(target), directory=str(target.parent),
                size=size, identity_id=session.identity_id, identity_name=identity_name,
                status="completed",
            )
            await _toast(page, target.name, str(target.parent), "completed")

        def _bind(page) -> None:
            key = id(page)
            if key in attached:
                return
            attached.add(key)

            def _on_download(download) -> None:
                task = asyncio.create_task(_save_async(download, page))
                session.bg_tasks.add(task)
                task.add_done_callback(session.bg_tasks.discard)

            try:
                page.on("download", _on_download)
            except Exception:
                pass

        for existing in list(session.context.pages):
            _bind(existing)
        try:
            session.context.on("page", _bind)
        except Exception:
            pass

    async def _launch_task(self, identity_id: str, request_id: str) -> None:
        from camoufox.async_api import AsyncNewBrowser
        from camoufox.utils import driver_pid
        from .cli import _marker_guard, _write_runtime, record_history
        from .extensions import ExtensionSyncError

        mihomo = None
        event = "failed"
        session: Optional[_Session] = None
        try:
            ident = Identity.load(self.profiles_dir / identity_id / "identity.json")
            self._write_runtime_stage(identity_id, request_id, {
                "pid": self.pid, "mode": "daemon", "name": ident.name,
                "network_mode": ident.network_mode,
            })
            if self.created is not None:
                self._write_runtime_stage(identity_id, request_id, {"created": self.created})

            proxy_override = None
            if ident.network_mode == "proxy" and ident.proxy_source and ident.proxy_node:
                event = "network_failed"
                self._write_runtime_stage(identity_id, request_id, {"mihomo_source": ident.proxy_source})
                mihomo = await asyncio.get_running_loop().run_in_executor(
                    None, acquire_mihomo, self.profiles_dir, identity_id, ident.proxy_source, ident.proxy_node,
                )
                event = "failed"
                proxy_override = f"socks5://127.0.0.1:{mihomo.port}"
                self._write_runtime_stage(identity_id, request_id, {
                    "mihomo_pid": mihomo.pid, "mihomo_source": mihomo.source, "mihomo_port": mihomo.port,
                })

            label = f"{ident.name} · {ident.id[-6:]}"
            opts = build_launch_options(
                ident, profiles_dir=self.profiles_dir,
                proxy_override=proxy_override,
                marker_label=label,
            )
            saved_tabs = read_hibernated_tabs(self.profiles_dir, identity_id)

            async with self.spawn_lock:
                self.driver_pid = driver_pid(self.playwright) or self.driver_pid
                before = _all_descendants(self.driver_pid, _process_children()) if self.driver_pid else set()
                ctx = await AsyncNewBrowser(self.playwright, **opts)
                after = _all_descendants(self.driver_pid, _process_children()) if self.driver_pid else set()
                new_pids = sorted(after - before)
                browser_pid = 0
                browser_created = None
                if new_pids:
                    # Pick the parent-most new process (direct child of node driver if present).
                    cmap = _process_children()
                    direct = [p for p in cmap.get(self.driver_pid, []) if p in after - before]
                    browser_pid = direct[0] if direct else new_pids[0]
                    browser_created = _process_start_time(browser_pid)

            session = _Session(identity_id, request_id, ctx, mihomo, browser_pid, browser_created)
            self.sessions[identity_id] = session
            await self._attach_downloads(session, ident.name, host_downloads_dir())

            # Reuse initial page; restore hibernated tabs if present.
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            if saved_tabs:
                clear_hibernated_tabs(self.profiles_dir, identity_id)
                for idx, url in enumerate(saved_tabs):
                    try:
                        target_page = page if idx == 0 else await ctx.new_page()
                        asyncio.create_task(target_page.goto(url, wait_until="domcontentloaded", timeout=30000))
                    except Exception:
                        pass
            try:
                await page.evaluate("document.title = " + json.dumps("Cacer · " + label))
            except Exception:
                pass

            updates: Dict[str, Any] = {"status": "running"}
            if browser_pid:
                updates["browser_pid"] = browser_pid
            if browser_created is not None:
                updates["browser_created"] = browser_created
            self._write_runtime_stage(identity_id, request_id, updates)
            event = "closed"

            def _on_close(_ctx=None) -> None:
                session.closed.set()

            ctx.on("close", _on_close)
            engine = getattr(ctx, "browser", None)
            if engine is not None:
                try:
                    engine.on("disconnected", _on_close)
                except Exception:
                    pass

            # Wait purely on event signal (zero 250ms polling burn!).
            while not session.closed.is_set():
                if engine is not None and not engine.is_connected():
                    break
                try:
                    await asyncio.wait_for(session.closed.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    try:
                        if not [p for p in ctx.pages if not p.is_closed()]:
                            await asyncio.sleep(0.5)
                            if not [p for p in ctx.pages if not p.is_closed()]:
                                break
                    except Exception:
                        break
            event = session.stop_event_name
        except ExtensionSyncError:
            event = "extension_failed"
        except Exception as exc:
            print(f"[daemon] {identity_id} error: {exc}", file=sys.stderr, flush=True)
            if session is None:
                event = event if event != "closed" else "failed"
        finally:
            if session is not None:
                self.sessions.pop(identity_id, None)
                try:
                    await asyncio.wait_for(session.context.close(), timeout=6.0)
                except Exception:
                    if session.browser_pid:
                        _kill_tree(session.browser_pid, {int(session.mihomo.pid) if session.mihomo else 0})
                for task in list(session.bg_tasks):
                    task.cancel()
                self._finish_session_record(session, event)
            else:
                if mihomo is not None:
                    try:
                        release_mihomo(self.profiles_dir, identity_id, mihomo.source)
                    except Exception:
                        pass
                with _marker_guard(self.profiles_dir, identity_id):
                    path = self.profiles_dir / identity_id / "runtime.json"
                    current = read_marker(path)
                    if current and current.get("request_id") == request_id:
                        path.unlink(missing_ok=True)
                        record_history(self.profiles_dir, identity_id, event)
            self.pending_launches = max(0, self.pending_launches - 1)
            self._schedule_idle_check()

    async def _stop_session(self, identity_id: str, request_id: str, hibernate: bool) -> Dict[str, Any]:
        session = self.sessions.get(identity_id)
        if session is None:
            return {"ok": False, "error": "会话不在守护进程中"}
        if request_id and session.request_id != request_id:
            return {"ok": False, "error": "运行实例已改变"}
        saved_count = 0
        if hibernate:
            urls: List[str] = []
            try:
                for p in list(session.context.pages):
                    if p.is_closed():
                        continue
                    url = str(p.url or "")
                    if url.startswith("http://") or url.startswith("https://"):
                        urls.append(url)
            except Exception:
                pass
            saved_count = save_hibernated_tabs(self.profiles_dir, identity_id, urls)
            session.hibernated = True
            session.stop_event_name = "hibernate"
        else:
            session.stop_event_name = "stop"
        session.closed.set()
        try:
            await asyncio.wait_for(session.context.close(), timeout=8.0)
        except Exception:
            if session.browser_pid:
                _kill_tree(session.browser_pid, {int(session.mihomo.pid) if session.mihomo else 0})
        for _ in range(40):
            if identity_id not in self.sessions:
                break
            await asyncio.sleep(0.1)
        return {"ok": True, "stopped": identity_id, "hibernated": hibernate, "saved_tabs": saved_count}

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
            req = json.loads(raw.decode("utf-8"))
            if not isinstance(req, dict) or not hmac.compare_digest(str(req.get("token") or ""), self.token):
                resp: Dict[str, Any] = {"ok": False, "error": "未授权"}
            else:
                action = str(req.get("action") or "")
                if action == "ping":
                    resp = {"ok": True, "pid": self.pid, "count": len(self.sessions), "ids": list(self.sessions)}
                elif action == "launch":
                    identity_id = str(req.get("id") or "")
                    request_id = str(req.get("request_id") or "")
                    if not identity_id or not request_id:
                        resp = {"ok": False, "error": "缺少参数"}
                    elif identity_id in self.sessions:
                        resp = {"ok": False, "error": "环境已在运行"}
                    else:
                        if self.idle_task and not self.idle_task.done():
                            self.idle_task.cancel()
                        self.pending_launches += 1
                        asyncio.create_task(self._launch_task(identity_id, request_id))
                        resp = {"ok": True, "pid": self.pid, "created": self.created, "request_id": request_id}
                elif action == "stop":
                    identity_id = str(req.get("id") or "")
                    request_id = str(req.get("request_id") or "")
                    hibernate = bool(req.get("hibernate", False))
                    resp = await self._stop_session(identity_id, request_id, hibernate)
                elif action == "shutdown":
                    for sid in list(self.sessions):
                        await self._stop_session(sid, "", False)
                    self.shutdown_event.set()
                    resp = {"ok": True}
                else:
                    resp = {"ok": False, "error": f"未知操作：{action}"}
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            try:
                writer.write((json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def run(self) -> int:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            self.playwright = pw
            self.server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
            port = int(self.server.sockets[0].getsockname()[1])
            state: Dict[str, Any] = {
                "pid": self.pid,
                "port": port,
                "token": self.token,
                "nonce": os.environ.get("CACER_DAEMON_NONCE", ""),
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            if self.created is not None:
                state["created"] = self.created
            write_text_atomic(daemon_state_path(self.profiles_dir), json.dumps(state, indent=2))
            self._schedule_idle_check(delay=10.0)
            try:
                await self.shutdown_event.wait()
            finally:
                self.server.close()
                await self.server.wait_closed()
                try:
                    cur = load_daemon_state(self.profiles_dir)
                    if cur and int(cur.get("pid") or 0) == self.pid:
                        daemon_state_path(self.profiles_dir).unlink(missing_ok=True)
                except OSError:
                    pass
        return 0


def run_daemon(profiles_dir: Path) -> int:
    return asyncio.run(BrowserDaemon(profiles_dir).run())

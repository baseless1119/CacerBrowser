"""Clash-style proxy subscriptions backed by a private mihomo core.

The operator imports a Clash configuration (local YAML, subscription URL, or
a profile already on disk from a Clash client). We validate it once, store a
normalised copy under <data_root>/subscriptions/, and expose the node names.
At launch every identity that selected a node from the same subscription
shares one mihomo core: that core exposes one local mixed listener per
identity, each pinned to the identity's node, so different identities use
different exits at the same time without touching the system proxy.

The runtime config handed to mihomo is deliberately minimal: only the chosen
proxies, inbound listeners, and a trivial rule set. Clash profiles frequently
carry rule sets, providers and fixed ports that would either conflict with
other instances or trigger network downloads; none of that is needed to
tunnel browser sessions through individual nodes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .fsutil import file_lock, write_bytes_atomic, write_text_atomic

SETTINGS_FILE = "settings.json"
SUBSCRIPTIONS_DIR = "subscriptions"
_SUBSCRIBE_UA = "clash-verge/v2.0.0"


def data_root(profiles_dir: Path) -> Path:
    """The storage root that also owns profiles/ (settings, subscriptions)."""
    return Path(profiles_dir).resolve().parent


def subscriptions_dir(root: Path) -> Path:
    path = Path(root) / SUBSCRIPTIONS_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


LABELS_FILE = "labels.json"
URLS_FILE = "urls.json"


def _labels_path(root: Path) -> Path:
    return subscriptions_dir(root) / LABELS_FILE


def _urls_path(root: Path) -> Path:
    return subscriptions_dir(root) / URLS_FILE


def _read_index(path: Path) -> Dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取订阅索引 {path.name}，已保留原文件") from exc
    if not isinstance(data, dict) or any(not isinstance(v, str) for v in data.values()):
        raise ValueError(f"订阅索引 {path.name} 格式不正确，已保留原文件")
    return data


def load_urls(root: Path) -> Dict[str, str]:
    return _read_index(_urls_path(root))


def _save_urls(root: Path, urls: Dict[str, str]) -> None:
    write_text_atomic(_urls_path(root), json.dumps(urls, ensure_ascii=False, indent=2))


def load_labels(root: Path) -> Dict[str, str]:
    return _read_index(_labels_path(root))


def _save_labels(root: Path, labels: Dict[str, str]) -> None:
    write_text_atomic(_labels_path(root), json.dumps(labels, ensure_ascii=False, indent=2))


def _source_path(root: Path, name: str) -> Path:
    path = subscriptions_dir(root) / Path(name).name
    if path.name != name or path.suffix.lower() not in (".yaml", ".yml") or path.is_symlink():
        raise ValueError("订阅名称无效")
    return path


def _revision(path: Path, labels: dict, urls: dict) -> str:
    # Includes the source type and alias: an in-flight refresh must not undo a
    # rename, a replacement by a file, or an intervening delete and reimport.
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes())
    digest.update(repr((path.name, stat.st_ino, stat.st_mtime_ns,
                        labels.get(path.name), urls.get(path.name))).encode())
    return digest.hexdigest()


def _commit_source(root: Path, path: Path, text: Optional[str], label: str, url: str) -> None:
    labels, urls = load_labels(root), load_urls(root)
    previous = {p: p.read_bytes() if p.exists() else None
                for p in (_labels_path(root), _urls_path(root))}
    written = []
    try:
        for values, value, index, save in (
            (labels, label, _labels_path(root), _save_labels),
            (urls, url, _urls_path(root), _save_urls),
        ):
            if values.get(path.name) == (value or None):
                continue
            if value:
                values[path.name] = value
            else:
                values.pop(path.name, None)
            save(root, values)
            written.append(index)
        if text is None:
            path.unlink()
        else:
            write_text_atomic(path, text)
    except BaseException as error:
        failures = []
        for index in reversed(written):
            try:
                original = previous[index]
                if original is None:
                    index.unlink(missing_ok=True)
                else:
                    write_bytes_atomic(index, original)
            except OSError:
                failures.append(index.name)
        if failures:
            raise RuntimeError("订阅索引回滚未完成，请检查 " + "、".join(failures)) from error
        raise


def rename_source(root: Path, name: str, label: str) -> Dict[str, Any]:
    """Store a human-friendly alias without renaming the YAML file.

    Identities reference subscriptions by file name, so the alias must live
    beside the file instead of replacing it.
    """
    path = _source_path(root, name)
    file_name = path.name
    if not path.is_file():
        raise ValueError(f"订阅不存在：{name}")
    labels = load_labels(root)
    label = (label or "").strip()
    if label:
        labels[file_name] = label
    else:
        labels.pop(file_name, None)
    _save_labels(root, labels)
    return {"name": file_name, "label": labels.get(file_name, path.stem)}


# ------------------------------------------------------------------ settings


def _settings_path(root: Path) -> Path:
    return Path(root) / SETTINGS_FILE


def load_settings(root: Path) -> Dict[str, Any]:
    path = _settings_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("无法读取设置文件，已保留原文件") from exc
    if not isinstance(data, dict):
        raise ValueError("设置格式不正确，已保留原文件")
    return data


def save_settings(root: Path, updates: Dict[str, Any]) -> Dict[str, Any]:
    data = load_settings(root)
    data.update(updates)
    write_text_atomic(
        _settings_path(root),
        json.dumps(data, indent=2, ensure_ascii=False),
    )
    return data


# --------------------------------------------------------------------- yaml


def _yaml():
    try:
        import yaml  # noqa: PLC0415 -- optional dependency, reported clearly
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError(
            "缺少 PyYAML，请先执行 pip install pyyaml"
        ) from exc
    return yaml


def _decode_text(raw: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sanitize_yaml_tabs(text: str) -> str:
    """Match Go yaml.v3 (mihomo / Clash Verge) tolerance for stray TAB characters."""
    cleaned = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    cleaned = re.sub(r"^\t+", lambda m: "  " * len(m.group(0)), cleaned, flags=re.MULTILINE)
    return cleaned


def _load_yaml_tolerant(yaml_mod, text: str):
    """Try strict safe_load first, then retry with TAB sanitization."""
    last_err = None
    for candidate in (text, _sanitize_yaml_tabs(text), _sanitize_yaml_tabs(text).replace("\t", "  ")):
        try:
            return yaml_mod.safe_load(candidate), None
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    return None, last_err


def _b64_decode_padded(text: str) -> bytes:
    cleaned = re.sub(r"\s+", "", text).replace("-", "+").replace("_", "/").rstrip("=")
    pad = (-len(cleaned)) % 4
    return base64.b64decode(cleaned + ("=" * pad), validate=True)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_port(value: Any) -> Optional[int]:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def _url_port(parsed: urllib.parse.SplitResult) -> Optional[int]:
    try:
        port = parsed.port
    except ValueError:
        return None
    return port if port is not None and 1 <= port <= 65535 else None


def _parse_query_raw(query: str) -> Dict[str, str]:
    """Parse URL query pairs with unquote (preserving literal '+' in base64/reality keys)."""
    result: Dict[str, str] = {}
    for pair in (query or "").split("&"):
        if not pair:
            continue
        key, _, val = pair.partition("=")
        result[urllib.parse.unquote(key)] = urllib.parse.unquote(val)
    return result


def _raw_password(parsed: urllib.parse.SplitResult) -> str:
    """Reconstruct password when URI userinfo contains ':' (e.g. hy2/trojan user:pass@host)."""
    if parsed.password is not None:
        user = urllib.parse.unquote(parsed.username or "")
        pw = urllib.parse.unquote(parsed.password)
        return f"{user}:{pw}"
    return urllib.parse.unquote(parsed.username or "")


def _unique_name(base_name: str, assigned: Set[str]) -> str:
    if base_name not in assigned:
        assigned.add(base_name)
        return base_name
    suffix = 2
    while f"{base_name}-{suffix}" in assigned:
        suffix += 1
    unique = f"{base_name}-{suffix}"
    assigned.add(unique)
    return unique


def _truthy_flag(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes")


def _parse_share_uri(uri: str, index: int) -> Optional[Dict[str, Any]]:
    """Convert common proxy share URIs (vmess/vless/trojan/ss/hy2) into a mihomo proxy dict."""
    raw = uri.strip()
    if not raw or "://" not in raw:
        return None
    scheme, rest = raw.split("://", 1)
    scheme = scheme.lower()

    if scheme == "vmess":
        body = rest.split("#", 1)[0].split("?", 1)[0]
        try:
            payload = json.loads(_decode_text(_b64_decode_padded(body)))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        server = str(payload.get("add") or "").strip()
        port = _safe_port(payload.get("port"))
        uid = str(payload.get("id") or "").strip()
        if not server or not port or not uid:
            return None
        name = str(payload.get("ps") or f"VMess-{index}").strip()
        net = str(payload.get("net") or "tcp").lower()
        tls = str(payload.get("tls") or "").lower() in ("tls", "1", "true")
        proxy: Dict[str, Any] = {
            "name": name,
            "type": "vmess",
            "server": server,
            "port": port,
            "uuid": uid,
            "alterId": _safe_int(payload.get("aid"), 0),
            "cipher": str(payload.get("scy") or "auto"),
            "udp": True,
        }
        if tls:
            proxy["tls"] = True
            sni = str(payload.get("sni") or payload.get("host") or "").strip()
            if sni:
                proxy["servername"] = sni
            if payload.get("fp"):
                proxy["client-fingerprint"] = str(payload["fp"])
            if _truthy_flag(str(payload.get("insecure") or payload.get("allowInsecure") or "")):
                proxy["skip-cert-verify"] = True
        if net == "ws":
            proxy["network"] = "ws"
            ws_opts: Dict[str, Any] = {"path": str(payload.get("path") or "/")}
            if payload.get("host"):
                ws_opts["headers"] = {"Host": str(payload["host"])}
            proxy["ws-opts"] = ws_opts
        elif net == "grpc":
            proxy["network"] = "grpc"
            if payload.get("path"):
                proxy["grpc-opts"] = {"grpc-service-name": str(payload["path"])}
        return proxy

    if scheme == "vless":
        parsed = urllib.parse.urlsplit(raw)
        server = parsed.hostname or ""
        port = _url_port(parsed)
        uid = urllib.parse.unquote(parsed.username or "")
        if not server or not port or not uid:
            return None
        qs = _parse_query_raw(parsed.query)
        q = lambda k, default="": qs.get(k, default)
        name = urllib.parse.unquote(parsed.fragment or "").strip() or f"VLESS-{index}"
        net = q("type", "tcp").lower()
        sec = q("security", "").lower()
        proxy = {
            "name": name,
            "type": "vless",
            "server": server,
            "port": port,
            "uuid": uid,
            "udp": True,
            "network": net,
        }
        if q("flow"):
            proxy["flow"] = q("flow")
        if sec in ("tls", "reality"):
            proxy["tls"] = True
            sni = q("sni") or q("host")
            if sni:
                proxy["servername"] = sni
            if q("fp"):
                proxy["client-fingerprint"] = q("fp")
            if _truthy_flag(q("allowInsecure") or q("insecure")):
                proxy["skip-cert-verify"] = True
            if sec == "reality":
                ropts: Dict[str, Any] = {}
                if q("pbk"):
                    ropts["public-key"] = q("pbk")
                if q("sid"):
                    ropts["short-id"] = q("sid")
                if ropts:
                    proxy["reality-opts"] = ropts
        if net == "ws":
            ws_opts = {"path": q("path", "/")}
            if q("host"):
                ws_opts["headers"] = {"Host": q("host")}
            proxy["ws-opts"] = ws_opts
        elif net == "grpc" and q("serviceName"):
            proxy["grpc-opts"] = {"grpc-service-name": q("serviceName")}
        return proxy

    if scheme == "trojan":
        parsed = urllib.parse.urlsplit(raw)
        server = parsed.hostname or ""
        port = _url_port(parsed)
        password = _raw_password(parsed)
        if not server or not port or not password:
            return None
        qs = _parse_query_raw(parsed.query)
        q = lambda k, default="": qs.get(k, default)
        name = urllib.parse.unquote(parsed.fragment or "").strip() or f"Trojan-{index}"
        proxy = {
            "name": name,
            "type": "trojan",
            "server": server,
            "port": port,
            "password": password,
            "udp": True,
        }
        sni = q("sni") or q("peer")
        if sni:
            proxy["sni"] = sni
        if q("fp"):
            proxy["client-fingerprint"] = q("fp")
        if _truthy_flag(q("allowInsecure") or q("insecure")):
            proxy["skip-cert-verify"] = True
        net = q("type", "tcp").lower()
        if net == "ws":
            proxy["network"] = "ws"
            ws_opts = {"path": q("path", "/")}
            if q("host"):
                ws_opts["headers"] = {"Host": q("host")}
            proxy["ws-opts"] = ws_opts
        elif net == "grpc" and q("serviceName"):
            proxy["network"] = "grpc"
            proxy["grpc-opts"] = {"grpc-service-name": q("serviceName")}
        return proxy

    if scheme == "ss":
        frag = ""
        body = rest
        if "#" in body:
            body, frag = body.split("#", 1)
        body = body.split("?", 1)[0]
        name = urllib.parse.unquote(frag).strip() or f"SS-{index}"
        if "@" not in body:
            try:
                body = _decode_text(_b64_decode_padded(body))
            except Exception:
                return None
        if "@" not in body:
            return None
        userinfo, hostport = body.rsplit("@", 1)
        if ":" not in userinfo:
            try:
                userinfo = _decode_text(_b64_decode_padded(userinfo))
            except Exception:
                return None
        if ":" not in userinfo or ":" not in hostport:
            return None
        cipher, password = userinfo.split(":", 1)
        cipher = urllib.parse.unquote(cipher)
        password = urllib.parse.unquote(password)
        parsed_hp = urllib.parse.urlsplit(f"ss://{hostport}")
        server = parsed_hp.hostname or ""
        port = _url_port(parsed_hp)
        if not server or not port or not cipher:
            return None
        return {
            "name": name,
            "type": "ss",
            "server": server,
            "port": port,
            "cipher": cipher,
            "password": password,
            "udp": True,
        }

    if scheme in ("hysteria2", "hy2"):
        parsed = urllib.parse.urlsplit(raw)
        server = parsed.hostname or ""
        port = _url_port(parsed)
        password = _raw_password(parsed)
        if not server or not port or not password:
            return None
        qs = _parse_query_raw(parsed.query)
        q = lambda k, default="": qs.get(k, default)
        name = urllib.parse.unquote(parsed.fragment or "").strip() or f"Hysteria2-{index}"
        proxy = {
            "name": name,
            "type": "hysteria2",
            "server": server,
            "port": port,
            "password": password,
        }
        if q("sni"):
            proxy["sni"] = q("sni")
        if _truthy_flag(q("insecure") or q("allowInsecure")):
            proxy["skip-cert-verify"] = True
        if q("obfs"):
            proxy["obfs"] = q("obfs")
            if q("obfs-password"):
                proxy["obfs-password"] = q("obfs-password")
        return proxy

    return None


def _parse_uri_lines(text: str) -> Optional[Dict[str, Any]]:
    """Parse newline-separated proxy share URIs (plaintext or base64-encoded)."""
    candidates = [text]
    stripped = text.strip()
    if stripped and "://" not in stripped:
        try:
            decoded = _decode_text(_b64_decode_padded(stripped))
            if "://" in decoded:
                candidates.insert(0, decoded)
        except Exception:
            pass
    for candidate in candidates:
        proxies: List[Dict[str, Any]] = []
        assigned_names: Set[str] = set()
        for line in candidate.splitlines():
            item = _parse_share_uri(line, len(proxies) + 1)
            if not item:
                continue
            item["name"] = _unique_name(item["name"], assigned_names)
            proxies.append(item)
        if proxies:
            return {"proxies": proxies}
    return None


def parse_v2rayn_db(db_path: Path) -> Dict[str, Any]:
    """Read proxy nodes from v2rayN's `guiNDB.db` SQLite database (v6 & v7 schemas)."""
    if not db_path.is_file():
        raise ValueError(f"找不到 v2rayN 数据库：{db_path}")
    # v2rayN EConfigType: 1=VMess, 3=Shadowsocks, 4=SOCKS, 5=VLESS, 6=Trojan,
    # 7=Hysteria2, 8=TUIC, 9=WireGuard, 10=HTTP.
    type_map = {1: "vmess", 3: "ss", 4: "socks5", 5: "vless", 6: "trojan", 7: "hysteria2", 10: "http"}
    with tempfile.TemporaryDirectory(prefix="cacer-v2rayn-") as tmp:
        copy = Path(tmp) / "guiNDB.db"
        shutil.copy2(db_path, copy)
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.is_file():
                shutil.copy2(sidecar, copy.with_name(copy.name + suffix))
        conn = sqlite3.connect(str(copy))
        conn.row_factory = sqlite3.Row
        try:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(ProfileItem)").fetchall()}
            if not cols:
                raise ValueError("不是有效的 v2rayN guiNDB.db（缺少 ProfileItem 表）")
            rows = conn.execute("SELECT * FROM ProfileItem").fetchall()
        finally:
            conn.close()

    proxies: List[Dict[str, Any]] = []
    assigned_names: Set[str] = set()
    for row in rows:
        data = dict(row)
        ptype = type_map.get(_safe_int(data.get("ConfigType"), 0))
        if not ptype:
            continue
        server = str(data.get("Address") or "").strip()
        port = _safe_port(data.get("Port"))
        if not server or not port:
            continue
        base_name = str(data.get("Remarks") or f"{ptype.upper()}-{len(proxies) + 1}").strip()
        name = _unique_name(base_name, assigned_names)

        # v2rayN v7.x moved credentials from Id -> Password and SOCKS/HTTP user from Security -> Username.
        uid = str(data.get("Password") or data.get("Id") or "").strip()
        username = str(data.get("Username") or data.get("Security") or "").strip()
        sec = str(data.get("Security") or "").strip()
        stream_sec = str(data.get("StreamSecurity") or "").strip().lower()
        net = str(data.get("Network") or "tcp").strip().lower()
        sni = str(data.get("Sni") or "").strip()
        host = str(data.get("RequestHost") or "").strip()
        path = str(data.get("Path") or "").strip()

        proxy: Dict[str, Any] = {"name": name, "type": ptype, "server": server, "port": port}
        if ptype == "vmess":
            if not uid:
                continue
            proxy.update({"uuid": uid, "alterId": _safe_int(data.get("AlterId"), 0), "cipher": sec or "auto", "udp": True})
        elif ptype == "vless":
            if not uid:
                continue
            proxy.update({"uuid": uid, "udp": True, "network": net})
            if data.get("Flow"):
                proxy["flow"] = str(data["Flow"])
        elif ptype == "trojan":
            if not uid:
                continue
            proxy.update({"password": uid, "udp": True})
            if sni:
                proxy["sni"] = sni
            if data.get("Fingerprint"):
                proxy["client-fingerprint"] = str(data["Fingerprint"])
        elif ptype == "ss":
            ss_cipher = str(data.get("Method") or sec or "").strip()
            if not uid or not ss_cipher:
                continue
            proxy.update({"cipher": ss_cipher, "password": uid, "udp": True})
        elif ptype == "hysteria2":
            if not uid:
                continue
            proxy["password"] = uid
            if sni:
                proxy["sni"] = sni
            if data.get("Obfs"):
                proxy["obfs"] = str(data["Obfs"])
                if data.get("ObfsPassword"):
                    proxy["obfs-password"] = str(data["ObfsPassword"])
        elif ptype in ("socks5", "http"):
            if username:
                proxy["username"] = username
            if uid:
                proxy["password"] = uid

        if _truthy_flag(str(data.get("AllowInsecure") or "")):
            proxy["skip-cert-verify"] = True

        if ptype in ("vmess", "vless") and stream_sec in ("tls", "reality"):
            proxy["tls"] = True
            if sni or host:
                proxy["servername"] = sni or host
            if data.get("Fingerprint"):
                proxy["client-fingerprint"] = str(data["Fingerprint"])
            if stream_sec == "reality":
                ropts: Dict[str, Any] = {}
                if data.get("PublicKey"):
                    ropts["public-key"] = str(data["PublicKey"])
                if data.get("ShortId"):
                    ropts["short-id"] = str(data["ShortId"])
                if ropts:
                    proxy["reality-opts"] = ropts
        if ptype in ("vmess", "vless", "trojan") and net == "ws":
            proxy["network"] = "ws"
            ws_opts: Dict[str, Any] = {"path": path or "/"}
            if host:
                ws_opts["headers"] = {"Host": host}
            proxy["ws-opts"] = ws_opts
        elif ptype in ("vmess", "vless", "trojan") and net == "grpc" and path:
            proxy["network"] = "grpc"
            proxy["grpc-opts"] = {"grpc-service-name": path}

        proxies.append(proxy)
    if not proxies:
        raise ValueError("v2rayN 数据库中没有可导入的节点")
    return {"proxies": proxies}


def parse_config_text(text: str) -> Dict[str, Any]:
    """Parse Clash YAML, Base64 YAML, or vmess/vless/trojan/ss/hy2 share URI lists."""
    yaml = _yaml()
    source = text.strip()
    if not source:
        raise ValueError("配置内容为空")

    if any(source.lstrip().lower().startswith(p) for p in ("vmess://", "vless://", "trojan://", "ss://", "hy2://", "hysteria2://")):
        uri_cfg = _parse_uri_lines(source)
        if uri_cfg:
            return uri_cfg

    config, yaml_err = _load_yaml_tolerant(yaml, source)
    if not isinstance(config, dict) or not isinstance(config.get("proxies"), list):
        uri_cfg = _parse_uri_lines(source)
        if uri_cfg:
            return uri_cfg
        try:
            decoded = _b64_decode_padded(source)
            decoded_cfg, _ = _load_yaml_tolerant(yaml, _decode_text(decoded))
            if isinstance(decoded_cfg, dict) and isinstance(decoded_cfg.get("proxies"), list):
                config = decoded_cfg
                yaml_err = None
        except Exception:  # noqa: BLE001 -- not base64 either
            pass
    if not isinstance(config, dict):
        if yaml_err is not None:
            mark = getattr(yaml_err, "problem_mark", None)
            if mark is not None:
                raise ValueError(
                    f"无法解析该配置（第 {mark.line + 1} 行语法错误：{getattr(yaml_err, 'problem', yaml_err)}）"
                )
        raise ValueError("无法解析该配置：请确认是有效的 Clash YAML 或节点分享链接")
    proxies = config.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        raise ValueError("该配置中没有 proxies 节点，无法导入")
    if not any(isinstance(item, dict) and item.get("name") for item in proxies):
        raise ValueError("该配置的 proxies 缺少有效节点名称")
    return config


def node_list(config: Dict[str, Any]) -> List[Dict[str, str]]:
    nodes: List[Dict[str, str]] = []
    seen = set()
    for item in config.get("proxies") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        nodes.append({"name": name, "type": str(item.get("type") or "")})
    return nodes


# --------------------------------------------------------------- import io


def _sanitize_name(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return cleaned[:60] or "subscription"


def _name_from_url(url: str) -> str:
    tail = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    if "." in tail:
        tail = tail.rsplit(".", 1)[0]
    return _sanitize_name(tail)


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": _SUBSCRIBE_UA, "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return response.read()
    except Exception as exc:  # noqa: BLE001 -- surfaced as a user message
        raise RuntimeError(f"下载订阅失败：{exc}") from exc


def import_subscription(
    root: Path,
    *,
    kind: str,
    value: str,
    name: Optional[str] = None,
    label: Optional[str] = None,
    commit_lock=None,
    conflict: str = "copy",
    expected: str = "",
    refreshing: bool = False,
) -> Dict[str, Any]:
    """kind: file | url | text. Returns the stored subscription summary."""
    value = (value or "").strip()
    if not value:
        raise ValueError("订阅内容不能为空")
    if kind == "file":
        path = Path(value).expanduser()
        if not path.is_file():
            raise ValueError(f"文件不存在：{path}")
        if path.suffix.lower() == ".db":
            config = parse_v2rayn_db(path)
            default_name = "v2rayN"
        else:
            raw = path.read_bytes()
            config = parse_config_text(_decode_text(raw))
            default_name = path.stem
    elif kind == "url":
        if not value.lower().startswith(("http://", "https://")):
            raise ValueError("订阅链接必须以 http:// 或 https:// 开头")
        raw = _fetch(value)
        config = parse_config_text(_decode_text(raw))
        default_name = _name_from_url(value)
    elif kind == "text":
        config = parse_config_text(value)
        default_name = "subscription"
    else:
        raise ValueError(f"不支持的导入方式：{kind}")

    nodes = node_list(config)
    if not nodes:
        raise ValueError("该配置中没有可用的代理节点")

    if conflict not in {"copy", "ask", "skip", "replace"}:
        raise ValueError("未知的同名配置处理方式")
    file_name = name if refreshing else _sanitize_name(name or default_name)
    if not file_name.lower().endswith((".yaml", ".yml")):
        file_name += ".yaml"
    if hasattr(os.path, "isreserved") and os.path.isreserved(file_name):
        file_name = "_" + file_name
    label_text = (label or "").strip()
    serialized = _yaml().safe_dump(config, allow_unicode=True, sort_keys=False)
    with commit_lock or file_lock(Path(root) / ".shadowfox.lock"):
        folder = subscriptions_dir(root)
        occupied = {p.name.casefold(): p.name for p in folder.iterdir()}
        labels, urls = load_labels(root), load_urls(root)
        actual = occupied.get(file_name.casefold())
        if actual is None and conflict == "replace":
            raise ValueError("原订阅已移除，请重新核对")
        if actual:
            existing = _source_path(root, actual)
            if not existing.is_file():
                raise ValueError("同名订阅文件不可用")
            revision = _revision(existing, labels, urls)
            if conflict == "ask":
                return {"conflict": True, "name": actual, "label": labels.get(actual, existing.stem),
                        "revision": revision, "remote": bool(urls.get(actual)), "count": len(nodes)}
            if conflict == "skip":
                return {"skipped": True, "name": actual}
            if conflict == "replace":
                if expected != revision:
                    raise ValueError("订阅在确认期间已变化，请重新核对")
                file_name = actual
            else:
                stem, ext = existing.stem, existing.suffix
                number = 2
                while f"{stem}-{number}{ext}".casefold() in occupied:
                    number += 1
                file_name = f"{stem}-{number}{ext}"
                if label_text and label_text in labels.values():
                    label_text = f"{label_text} ({number})"
        target = _source_path(root, file_name)
        _commit_source(root, target, serialized, label_text, value if kind == "url" else "")
    return {
        "name": file_name,
        "label": label_text or Path(file_name).stem,
        "path": str(target),
        "url": value if kind == "url" else "",
        "updated_at": _mtime(target),
        "nodes": nodes,
        "count": len(nodes),
    }


def refresh_source(root: Path, name: str, *, commit_lock=None) -> Dict[str, Any]:
    """Re-fetch a URL-imported subscription in place, keeping its filename and label."""
    with file_lock(Path(root) / ".shadowfox.lock"):
        path = _source_path(root, name)
        if not path.is_file():
            raise ValueError(f"订阅不存在：{name}")
        urls, labels = load_urls(root), load_labels(root)
        url = (urls.get(name) or "").strip()
        if not url:
            raise ValueError("该订阅是本地文件导入的，没有可更新的订阅链接")
        revision = _revision(path, labels, urls)
    return import_subscription(
        root, kind="url", value=url, name=name, label=labels.get(name, ""),
        conflict="replace", expected=revision, refreshing=True, commit_lock=commit_lock,
    )


def _mtime(path: Path) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        return ""


def list_sources(root: Path) -> List[Dict[str, Any]]:
    labels = load_labels(root)
    urls = load_urls(root)
    out: List[Dict[str, Any]] = []
    for path in sorted(subscriptions_dir(root).glob("*")):
        if path.suffix.lower() not in (".yaml", ".yml") or not path.is_file():
            continue
        try:
            config = parse_config_text(path.read_text(encoding="utf-8"))
            count = len(node_list(config))
        except (OSError, ValueError):
            count = 0
        out.append({
            "name": path.name,
            "label": labels.get(path.name, path.stem),
            "path": str(path),
            "url": urls.get(path.name, ""),
            "updated_at": _mtime(path),
            "nodes": count,
        })
    return out


def load_source(root: Path, name: str) -> Dict[str, Any]:
    path = _source_path(root, name)
    if not path.is_file():
        raise ValueError(f"订阅不存在：{name}")
    return parse_config_text(path.read_text(encoding="utf-8"))


def delete_source(root: Path, name: str) -> Dict[str, Any]:
    path = _source_path(root, name)
    if not path.is_file():
        raise ValueError(f"订阅不存在：{name}")
    _commit_source(root, path, None, "", "")
    return {"deleted": path.name}


# -------------------------------------------------------- core discovery


def _candidate_cores(root: Path) -> List[Path]:
    code_root = Path(__file__).resolve().parent.parent
    names = ("mihomo.exe", "mihomo") if os.name == "nt" else ("mihomo",)
    dirs: List[Path] = [
        Path(root) / "runtime" / "mihomo",
        Path(root) / "tools",
        Path(root) / "bin",
        Path(root),
        code_root / "runtime" / "mihomo",
        code_root / "tools",
        code_root / "bin",
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data)
        dirs.extend([base / "Cacer" / "mihomo", base / "Cacer", base / "ShadowFox" / "mihomo", base / "ShadowFox", base / "mihomo"])
    app_dir = os.environ.get("APPDATA")
    if app_dir:
        dirs.extend([Path(app_dir) / "Cacer" / "mihomo", Path(app_dir) / "ShadowFox" / "mihomo"])
    out: List[Path] = []
    for directory in dirs:
        for name in names:
            out.append(directory / name)
    return out


def _clash_install_roots() -> List[Path]:
    """Install directories of Clash clients, read from the Windows registry."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows Python
        return []
    locations = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    roots: List[Path] = []
    for hive, path in locations:
        try:
            with winreg.OpenKey(hive, path) as parent:
                count = winreg.QueryInfoKey(parent)[0]
                for index in range(count):
                    try:
                        name = winreg.EnumKey(parent, index)
                        with winreg.OpenKey(parent, name) as entry:
                            display = str(winreg.QueryValueEx(entry, "DisplayName")[0])
                            if not re.search(r"clash|mihomo", display, re.I):
                                continue
                            location = ""
                            try:
                                location = str(
                                    winreg.QueryValueEx(entry, "InstallLocation")[0]
                                )
                            except OSError:
                                pass
                            # Registry values are often quoted paths.
                            location = location.strip().strip('"')
                            if not location:
                                try:
                                    icon = str(
                                        winreg.QueryValueEx(entry, "DisplayIcon")[0]
                                    ).strip().strip('"')
                                    location = str(Path(icon).parent)
                                except OSError:
                                    location = ""
                    except OSError:
                        continue
                    if location:
                        roots.append(Path(location))
        except OSError:
            continue
    return roots


def _clash_client_cores() -> List[Path]:
    """Best-effort locations of a Clash Verge bundled mihomo sidecar."""
    if os.name != "nt":
        return []
    bases = [
        os.environ.get("LOCALAPPDATA"),
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
    ]
    roots: List[Path] = []
    for base in bases:
        if not base:
            continue
        base_path = Path(base)
        roots.extend([
            base_path / "Programs" / "Clash Verge",
            base_path / "Clash Verge",
            base_path / "Programs" / "clash-verge",
            base_path / "Programs" / "io.github.clash-verge-rev.clash-verge-rev",
        ])
    roots.extend(_clash_install_roots())
    found: List[Path] = []
    seen = set()
    for root in roots:
        if root in seen or not root.is_dir():
            continue
        seen.add(root)
        for directory in (root, root / "resources"):
            if not directory.is_dir():
                continue
            try:
                entries = directory.iterdir()
            except OSError:
                continue
            for entry in entries:
                lower = entry.name.lower()
                if (
                    entry.is_file()
                    and lower.endswith(".exe")
                    and "mihomo" in lower
                    and entry not in found
                ):
                    found.append(entry)

    def rank(path: Path):
        name = path.name.lower()
        return (
            0 if name in ("mihomo.exe", "verge-mihomo.exe") else 1,
            "alpha" in name or "beta" in name,
            name,
        )

    return sorted(found, key=rank)


def find_core(root: Path) -> Optional[Path]:
    configured = load_settings(root).get("mihomo_path")
    if configured:
        path = Path(str(configured)).expanduser()
        if path.is_file():
            return path
    for candidate in _candidate_cores(root):
        if candidate.is_file():
            return candidate
    which = shutil.which("mihomo")
    if which:
        return Path(which)
    for candidate in _clash_client_cores():
        return candidate
    return None


def detect_core(root: Path) -> Dict[str, Any]:
    path = find_core(root)
    return {
        "found": path is not None,
        "path": str(path) if path else None,
        "searched": [str(p) for p in _candidate_cores(root)],
    }


# ---------------------------------------------------------- clash profiles


def _clash_display_names(directory: Path) -> Dict[str, str]:
    """Map profile file names to the names shown in the Clash client.

    Clash Verge keeps a profiles.yaml next to the profiles folder whose items
    carry the user-visible name; the YAML files themselves are opaque uids.
    """
    index = directory.parent / "profiles.yaml"
    if not index.is_file():
        return {}
    try:
        data = _yaml().safe_load(index.read_text(encoding="utf-8", errors="replace")) or {}
    except Exception:  # noqa: BLE001 -- lenient, fall back to file stems
        return {}
    out: Dict[str, str] = {}
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        file_name = str(item.get("file") or f"{item.get('uid') or ''}.yaml")
        title = str(item.get("name") or "").strip()
        if title:
            out[file_name] = title
    return out


def _v2rayn_db_candidates() -> List[Path]:
    home = Path.home()
    app_data = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    candidates = [
        app_data / "v2rayN" / "guiConfigs" / "guiNDB.db",
        local_app / "v2rayN" / "guiConfigs" / "guiNDB.db",
        home / "v2rayN" / "guiConfigs" / "guiNDB.db",
    ]
    for drive in ("C:", "D:", "E:"):
        for folder in ("v2rayN", "v2rayN-windows-64", "Tools\\v2rayN", "Green\\v2rayN", "Program Files\\v2rayN"):
            candidates.append(Path(f"{drive}\\{folder}\\guiConfigs\\guiNDB.db"))
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-Process v2rayN -ErrorAction SilentlyContinue | Select-Object -First 1).Path"],
                capture_output=True, text=True, timeout=3,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            exe = (proc.stdout or "").strip()
            if exe:
                candidates.insert(0, Path(exe).parent / "guiConfigs" / "guiNDB.db")
        except Exception:
            pass
    return candidates


def discover_clash_configs() -> List[Dict[str, Any]]:
    """Auto-discover local proxy configs from Clash Verge, CFW, FlClash, Mihomo Party, Nyanpasu, and v2rayN."""
    home = Path.home()
    app_data = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    local_app = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    directories: List[tuple[str, Path]] = [
        ("Clash Verge", app_data / "io.github.clash-verge-rev.clash-verge-rev" / "profiles"),
        ("Clash Verge", app_data / "com.github.clash-verge-rev.clash-verge-rev" / "profiles"),
        ("Clash Verge", app_data / "clash-verge" / "profiles"),
        ("Clash Verge", app_data / "Clash Verge" / "profiles"),
        ("FlClash", app_data / "com.follow.clash" / "profiles"),
        ("FlClash", local_app / "FlClash" / "profiles"),
        ("Mihomo Party", app_data / "mihomo-party" / "profiles"),
        ("Clash Party", app_data / "clash-party" / "profiles"),
        ("Clash Nyanpasu", app_data / "clash-nyanpasu" / "profiles"),
        ("Sparkle", app_data / "sparkle" / "profiles"),
        ("Clash", home / ".config" / "clash" / "profiles"),
        ("Clash Verge", home / ".config" / "clash-verge" / "profiles"),
        ("Mihomo", home / ".config" / "mihomo" / "profiles"),
    ]
    single_files: List[tuple[str, Path]] = [
        ("Clash", home / ".config" / "clash" / "config.yaml"),
        ("Clash", home / ".config" / "clash" / "config.yml"),
    ]
    seen = set()
    out: List[Dict[str, Any]] = []

    def add(entry: Path, client: str, titles: Optional[Dict[str, str]] = None) -> None:
        if entry in seen or not entry.is_file():
            return
        seen.add(entry)
        try:
            count = len(node_list(parse_config_text(
                entry.read_text(encoding="utf-8", errors="replace")
            )))
        except (OSError, ValueError):
            return
        if count:
            title = (titles or {}).get(entry.name, "").strip()
            if title.lower().endswith((".yaml", ".yml")):
                title = title.rsplit(".", 1)[0]
            out.append({
                "name": title or entry.stem,
                "file": entry.name,
                "path": str(entry),
                "nodes": count,
                "client": client,
            })

    for client, directory in directories:
        if not directory.is_dir():
            continue
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        titles = _clash_display_names(directory)
        for entry in entries:
            if entry.suffix.lower() in (".yaml", ".yml"):
                add(entry, client, titles)
    for client, entry in single_files:
        add(entry, client)

    for db_path in _v2rayn_db_candidates():
        if db_path in seen or not db_path.is_file():
            continue
        seen.add(db_path)
        try:
            count = len(node_list(parse_v2rayn_db(db_path)))
        except Exception:
            continue
        if count:
            out.append({
                "name": "v2rayN 节点",
                "file": db_path.name,
                "path": str(db_path),
                "nodes": count,
                "client": "v2rayN",
            })
    return out


# --------------------------------------------------------------- mihomo run
#
# One mihomo core is shared by every identity that routes through the same
# subscription. Each identity owns one inbound listener (mixed HTTP/SOCKS) on
# its own ephemeral port and the listener is pinned to that identity's node,
# so identities still get independent exits while the core (and its ~60 MB
# working set) is started only once.
#
# Ownership is coordinated through a state file per subscription plus the same
# msvcrt lock the CLI uses for identity mutations: the first helper to need the
# core spawns it, later helpers add their listener through the external
# controller API, and the last helper to leave stops the core.


@dataclass
class MihomoHandle:
    pid: int
    port: int
    config_path: Path
    log_path: Path
    source: str = ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cores_dir(root: Path) -> Path:
    path = Path(root) / "mihomo" / "cores"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _core_paths(root: Path, source_name: str, *, create: bool = True):
    import hashlib
    raw_name = Path(source_name).name
    stem = _sanitize_name(Path(raw_name).stem or raw_name)
    digest = hashlib.sha256(raw_name.casefold().encode("utf-8")).hexdigest()[:10]
    slug = f"{stem[:48]}-{digest}"
    base = _cores_dir(root) if create else Path(root) / "mihomo" / "cores"
    workdir = base / slug
    # The config MUST live inside mihomo's home directory: its control API
    # refuses to load files outside `-d` (unless listed in safe-paths).
    return (
        base / f"{slug}.json",
        workdir / "config.yaml",
        workdir / "mihomo.log",
        workdir,
    )


@contextmanager
def _core_lock(root: Path, timeout: float = 60.0):
    from .fsutil import file_lock
    with file_lock(Path(root) / "mihomo" / ".core.lock", timeout=timeout):
        yield


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _load_core_state(root: Path, source_name: str) -> Optional[Dict[str, Any]]:
    path, *_ = _core_paths(root, source_name, create=False)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_core_state(root: Path, source_name: str, state: Dict[str, Any]) -> None:
    path, *_ = _core_paths(root, source_name)
    write_text_atomic(path, json.dumps(state, indent=2, ensure_ascii=False))


def _delete_core_state(root: Path, source_name: str) -> None:
    path, *_ = _core_paths(root, source_name, create=False)
    try:
        path.unlink()
    except OSError:
        pass


def _api_call(
    state: Dict[str, Any],
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 3.0,
) -> int:
    port = int(state.get("api_port") or 0)
    if port <= 0:
        raise RuntimeError("代理内核缺少控制端口")
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {state.get('secret') or ''}",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return int(response.status)


def _core_alive(state: Optional[Dict[str, Any]]) -> bool:
    """True only when the control API answers, proving it is our mihomo."""
    if not state:
        return False
    try:
        _api_call(state, "GET", "/version", timeout=1.0)
        return True
    except Exception:  # noqa: BLE001 -- connection refused / timeout / 401
        return False


def _select_proxy(
    config: Dict[str, Any], node_name: str, alias: str
) -> Optional[Dict[str, Any]]:
    for item in config.get("proxies") or []:
        if isinstance(item, dict) and str(item.get("name")) == node_name:
            selected = dict(item)
            # A chain reference to a provider/group we removed would stop mihomo.
            selected.pop("dialer-proxy", None)
            # Fixed alias: rule syntax can never be broken by a node name that
            # carries a comma or other rule metacharacter.
            selected["name"] = alias
            return selected
    return None


GLOBAL_CORE_SOURCE = "__global__"


def _global_core_paths(root: Path, *, create: bool = True):
    base = Path(root) / "mihomo"
    workdir = base / "global"
    if create:
        workdir.mkdir(parents=True, exist_ok=True)
    return (
        base / "global.json",
        workdir / "config.yaml",
        workdir / "mihomo.log",
        workdir,
    )


def _load_global_core_state(root: Path) -> Optional[Dict[str, Any]]:
    path, *_ = _global_core_paths(root, create=False)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_global_core_state(root: Path, state: Dict[str, Any]) -> None:
    path, *_ = _global_core_paths(root)
    write_text_atomic(path, json.dumps(state, indent=2, ensure_ascii=False))


def _delete_global_core_state(root: Path) -> None:
    path, *_ = _global_core_paths(root, create=False)
    try:
        path.unlink()
    except OSError:
        pass


def _shared_runtime_config(
    config: Dict[str, Any],
    entries: Dict[str, Dict[str, Any]],
    api_port: int,
    secret: str,
    *,
    configs_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    proxies: List[Dict[str, Any]] = []
    listeners: List[Dict[str, Any]] = []
    for identity_id, entry in entries.items():
        alias = str(entry.get("alias") or f"SHADOWFOX-{identity_id}")
        src_name = str(entry.get("source") or "")
        src_config = (configs_by_source.get(src_name) if configs_by_source and src_name else config)
        if not src_config:
            continue
        proxy = _select_proxy(src_config, str(entry.get("node") or ""), alias)
        if proxy is None:
            continue  # node disappeared from the subscription after a refresh
        proxies.append(proxy)
        listeners.append({
            "name": f"shadowfox-{identity_id}",
            "type": "mixed",
            "port": int(entry["port"]),
            "listen": "127.0.0.1",
            # Pinning the inbound to this identity's proxy is what keeps two
            # environments on the same core from sharing an exit.
            "proxy": alias,
        })
    return {
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "warning",
        "ipv6": False,
        "external-controller": f"127.0.0.1:{api_port}",
        "secret": secret,
        "proxies": proxies,
        "listeners": listeners,
        "rules": ["MATCH,DIRECT"],
    }


def _geo_sources() -> List[Path]:
    """Existing MMDB files from local Clash clients (mihomo needs one)."""
    home = Path.home()
    app_data = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    return [
        app_data / "io.github.clash-verge-rev.clash-verge-rev" / "Country.mmdb",
        app_data / "clash-verge" / "Country.mmdb",
        app_data / "Clash Verge" / "Country.mmdb",
        home / ".config" / "clash" / "Country.mmdb",
        home / ".config" / "mihomo" / "Country.mmdb",
        home / ".config" / "clash-verge" / "Country.mmdb",
    ]


def _ensure_geo(workdir: Path, root: Path) -> None:
    """Seed Country.mmdb so mihomo does not block trying to download it.

    Without a local database mihomo logs "Can't find MMDB, start download" and
    never opens its port until the request finishes. Reuse a Clash client's
    copy, cached once under our runtime dir and hard-linked per identity.
    """
    target = workdir / "Country.mmdb"
    if target.exists():
        return
    source = next((path for path in _geo_sources() if path.is_file()), None)
    if source is None:
        return
    shared = root / "mihomo" / "Country.mmdb"
    try:
        if not shared.is_file():
            shared.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, shared)
        try:
            os.link(shared, target)
        except OSError:
            shutil.copyfile(shared, target)
    except OSError:
        pass


def _tail(path: Path, lines: int = 8) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:]).strip()


def _entry(identity_id: str, node_name: str, port: int, source_name: str = "") -> Dict[str, Any]:
    return {
        "port": int(port),
        "node": node_name,
        "source": source_name,
        "alias": f"SHADOWFOX-{identity_id}",
        # The owner process (daemon or legacy helper) that requested this listener.
        "owner": os.getpid(),
    }


def _load_configs_for_entries(
    root: Path,
    entries: Dict[str, Dict[str, Any]],
    *,
    default_source: str = "",
    default_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    cache: Dict[str, Dict[str, Any]] = {}
    if default_source and default_config is not None:
        cache[default_source] = default_config
    for entry in entries.values():
        src = str(entry.get("source") or default_source)
        if not src or src in cache:
            continue
        try:
            cache[src] = load_source(root, src)
        except (OSError, ValueError):
            pass
    return cache


def _write_core_config(
    root: Path,
    source_name: str,
    state: Dict[str, Any],
    config: Dict[str, Any],
    entries: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Regenerate the runtime YAML; returns the runtime dict that was written."""
    if source_name == GLOBAL_CORE_SOURCE:
        _, config_path, _, _ = _global_core_paths(root)
        configs = _load_configs_for_entries(root, entries)
        runtime = _shared_runtime_config(
            config, entries, int(state["api_port"]), str(state["secret"]),
            configs_by_source=configs,
        )
    else:
        _, config_path, _, _ = _core_paths(root, source_name)
        runtime = _shared_runtime_config(
            config, entries, int(state["api_port"]), str(state["secret"])
        )
    write_text_atomic(
        config_path, _yaml().safe_dump(runtime, allow_unicode=True, sort_keys=False)
    )
    return runtime


def _apply_core_config(
    root: Path,
    source_name: str,
    state: Dict[str, Any],
    config: Dict[str, Any],
    entries: Dict[str, Dict[str, Any]],
) -> bool:
    """Push a regenerated config to the live core; False means restart it."""
    _write_core_config(root, source_name, state, config, entries)
    config_path = (
        _global_core_paths(root)[1]
        if source_name == GLOBAL_CORE_SOURCE
        else _core_paths(root, source_name)[1]
    )
    try:
        _api_call(state, "PUT", "/configs?force=true", {"path": str(config_path)})
        return True
    except Exception:  # noqa: BLE001 -- old cores / hung API
        return False


def _wait_port(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def _spawn_core(
    root: Path,
    core: Path,
    source_name: str,
    config: Dict[str, Any],
    entries: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Start a fresh core for all `entries`; returns its persisted state."""
    _, config_path, log_path, workdir = (
        _global_core_paths(root)
        if source_name == GLOBAL_CORE_SOURCE
        else _core_paths(root, source_name)
    )
    workdir.mkdir(parents=True, exist_ok=True)
    _ensure_geo(workdir, root)
    state: Dict[str, Any] = {
        "source": source_name,
        "pid": 0,
        "api_port": _free_port(),
        "secret": uuid.uuid4().hex,
        "config_path": str(config_path),
        "log_path": str(log_path),
        "identities": entries,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    runtime = _write_core_config(root, source_name, state, config, entries)
    ports = [int(listener["port"]) for listener in runtime.get("listeners") or []]
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW
    log_file = open(log_path, "wb")
    try:
        proc = subprocess.Popen(
            [str(core), "-d", str(workdir), "-f", str(config_path)],
            cwd=str(workdir),
            creationflags=creationflags,
            stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        log_file.close()
        raise RuntimeError(f"无法启动 mihomo：{exc}") from exc
    state["pid"] = proc.pid
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                detail = _tail(log_path)
                message = f"mihomo 启动失败（退出码 {proc.returncode}）"
                if detail:
                    message += f"：{detail[-600:]}"
                raise RuntimeError(message)
            if _core_alive(state) and all(_wait_port(port, 0.2) for port in ports):
                if source_name == GLOBAL_CORE_SOURCE:
                    _save_global_core_state(root, state)
                else:
                    _save_core_state(root, source_name, state)
                return state
            time.sleep(0.2)
        stop_mihomo(proc.pid)
        detail = _tail(log_path)
        if "Can't find MMDB" in detail:
            message = (
                "mihomo 缺少 GeoIP 数据库（Country.mmdb），且无法自动下载；"
                "请先运行一次 Clash Verge 或手动指定内核"
            )
        else:
            message = "mihomo 启动超时（20 秒）"
        if detail:
            message += f"：{detail[-600:]}"
        raise RuntimeError(message)
    except BaseException:
        if proc.poll() is None:
            stop_mihomo(proc.pid)
        raise
    finally:
        log_file.close()


def acquire_mihomo(
    profiles_dir: Path,
    identity_id: str,
    source_name: str,
    node_name: str,
) -> MihomoHandle:
    """Attach this identity to the single global mihomo core across all subscriptions."""
    root = data_root(profiles_dir)
    core = find_core(root)
    if core is None:
        raise RuntimeError(
            "未找到 mihomo 内核，请先在“设置 → 代理内核”中指定 mihomo.exe 路径"
        )
    config = load_source(root, source_name)
    if _select_proxy(config, node_name, "probe") is None:
        raise ValueError(f"订阅中没有名为“{node_name}”的节点")

    with _core_lock(root):
        entries: Dict[str, Dict[str, Any]] = {}
        state = _load_global_core_state(root)
        if not _core_alive(state):
            state = None
        if state is not None:
            entries = {
                key: value
                for key, value in (state.get("identities") or {}).items()
                if isinstance(value, dict)
            }
            for key in list(entries):
                if key != identity_id and not _pid_alive(int(entries[key].get("owner") or 0)):
                    entries.pop(key)
            existing = entries.get(identity_id) or {}
            port = int(existing.get("port") or 0) or _free_port()
            entries[identity_id] = _entry(identity_id, node_name, port, source_name=source_name)
            if _apply_core_config(root, GLOBAL_CORE_SOURCE, state, config, entries) and _wait_port(port, 5):
                state["identities"] = entries
                _save_global_core_state(root, state)
                return MihomoHandle(
                    pid=int(state.get("pid") or 0),
                    port=port,
                    config_path=Path(state["config_path"]),
                    log_path=Path(state["log_path"]),
                    source=source_name,
                )
            stop_mihomo(int(state.get("pid") or 0))
            _delete_global_core_state(root)
        else:
            entries = {identity_id: _entry(identity_id, node_name, _free_port(), source_name=source_name)}

        state = _spawn_core(root, core, GLOBAL_CORE_SOURCE, config, entries)
        port = int(state["identities"][identity_id]["port"])
        return MihomoHandle(
            pid=int(state.get("pid") or 0),
            port=port,
            config_path=Path(state["config_path"]),
            log_path=Path(state["log_path"]),
            source=source_name,
        )


def release_mihomo(
    profiles_dir: Path,
    identity_id: str,
    source_name: Optional[str] = None,
) -> None:
    """Drop one identity's listener; stop the core when nobody is left.

    Safe to call twice (helper exit plus an explicit stop) and safe when the
    subscription name is unknown: callers without one fall back to scanning
    every core state.
    """
    root = data_root(profiles_dir)
    if not Path(root).is_dir():
        return
    try:
        # A short timeout keeps the GUI polling path responsive; a skipped
        # release is harmless because the next acquire prunes dead owners.
        with _core_lock(root, timeout=5.0):
            _release_locked(root, identity_id, source_name)
    except TimeoutError:
        return


def _release_locked(root: Path, identity_id: str, source_name: Optional[str]) -> None:
    candidates: List[Dict[str, Any]] = []
    global_state = _load_global_core_state(root)
    if global_state is not None:
        candidates.append(global_state)
    if source_name:
        state = _load_core_state(root, source_name)
        if state is not None:
            candidates.append(state)
    else:
        cores = Path(root) / "mihomo" / "cores"
        if cores.is_dir():
            for path in cores.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict):
                    candidates.append(data)

    for state in candidates:
        source = str(state.get("source") or "")
        entries = state.get("identities") or {}
        if identity_id not in entries:
            continue
        entries.pop(identity_id, None)
        for key in list(entries):
            if not _pid_alive(int(entries[key].get("owner") or 0)):
                entries.pop(key)
        if not entries:
            if _core_alive(state):
                stop_mihomo(int(state.get("pid") or 0))
            if source == GLOBAL_CORE_SOURCE:
                _delete_global_core_state(root)
            elif source:
                _delete_core_state(root, source)
            return
        if source == GLOBAL_CORE_SOURCE:
            if _apply_core_config(root, GLOBAL_CORE_SOURCE, state, {}, entries):
                state["identities"] = entries
                _save_global_core_state(root, state)
            return
        try:
            config = load_source(root, source)
        except (OSError, ValueError):
            return
        if _apply_core_config(root, source, state, config, entries):
            state["identities"] = entries
            _save_core_state(root, source, state)
        return


def stop_mihomo(pid: Optional[int]) -> None:
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True, text=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.kill(int(pid), 15)
    except Exception:  # noqa: BLE001 -- best-effort cleanup
        pass

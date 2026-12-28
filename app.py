"""GPT-1Plus1-Manager — 本地 Web 控制台后端 (FastAPI + uvicorn)。

功能：
  * 管理 ChatGPT Pro「1+1 滚动养号」两个槽位 (slot_a 主力 / slot_b 备用)
  * 代理连通性检查 + 隔离 Chrome 启动
  * Codex 指纹严格白名单精准清理
  * 主力号退役并扶正备用号

启动：python app.py   →  http://127.0.0.1:18990
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Awaitable, Callable, Optional

import uvicorn
from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

APP_VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state.json"
INDEX_FILE = BASE_DIR / "index.html"
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 18990

# 仅当本模块经 app.py 入口直接启动时持有 uvicorn.Server；TestClient / desktop_app 内嵌服务为 None。
_SERVER: Optional[uvicorn.Server] = None

# ---- 浏览器 / 槽位常量 ----
CLEAN_BROWSER_DIR = r"C:\CleanBrowser"
DEFAULT_SLOT_A_DIR = r"C:\CleanBrowser\OpenAI_Pro_New"
DEFAULT_SLOT_B_DIR = r"C:\CleanBrowser\OpenAI_Pro_Next"
DEFAULT_SLOT_B_LABEL = "下月接班备用号"
CHATGPT_URL = "https://chatgpt.com"

CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)

SLOT_IDS = ("slot_a", "slot_b")
ALLOWED_STATUSES = ("empty", "nurturing", "standby", "active_pro", "retired")
SLOT_A_CYCLE_DAYS = 28          # 4 周
SLOT_A_CASHOUT_DAY = 21         # 满 21 天进入第 4 周，可安全出 API 赠金
SLOT_B_NURTURE_DAYS = 14        # 满 14 天养满可接班
_DEFAULT_PROXY_HOST = "127.0.0.1"
_DEFAULT_PROXY_PORT = 17890
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_SLOT_DATE = date(2000, 1, 1)
MAX_SLOT_DATE = date(2100, 12, 31)

# =====================================================================
# Codex 清理白名单（逐项硬编码；绝不递归 .codex 根，绝不通配）
# =====================================================================
# 根目录不写死个人路径：优先读 CODEX_HOME 环境变量，否则用当前用户的 ~/.codex
CODEX_ROOT = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
CODEX_ROAMING_DIR = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "Codex"

CODEX_FILE_NAMES: tuple[str, ...] = (
    ".credentials.json",
    ".cockpit_codex_auth.json",
    ".cockpit_codex_auth.json.bak",
    "auth.json.bak",
    "auth.json.lock",
    "auth.lock",
    "cap_sid",
    "installation_id",
    ".codex-global-state.json",
    ".codex-global-state.json.bak",
    ".codex-global-state.json.bak.bak",
)
CODEX_DIR_NAMES: tuple[str, ...] = (
    "secrets",
    ".sandbox-secrets",
)
CODEX_WEB_NAME = "web"   # %APPDATA%\Codex\web

# 明确保护、永不作为清理目标的名字（用于文档与自测断言）
CODEX_PROTECTED_NAMES: tuple[str, ...] = (
    "config.toml", ".env", "worktrees", "skills", "agents", "projects", "memories", "sessions",
)

STATE_LOCK = threading.RLock()
CLEAN_LOCK = threading.Lock()


# =====================================================================
# 状态文件：默认值 / 原子读写
# =====================================================================
def default_state() -> dict[str, Any]:
    return {
        "proxy_host": _DEFAULT_PROXY_HOST,
        "proxy_port": _DEFAULT_PROXY_PORT,
        "slots": {
            "slot_a": {
                "label": "当前 Pro 主力号",
                "profile_dir": DEFAULT_SLOT_A_DIR,
                "status": "active_pro",
                "created_at": "2026-12-28",
                "pro_started_at": "2026-12-28",
                "last_opened_at": None,
                "open_count": 0,
                "notes": "",
            },
            "slot_b": {
                "label": DEFAULT_SLOT_B_LABEL,
                "profile_dir": DEFAULT_SLOT_B_DIR,
                "status": "empty",
                "created_at": None,
                "pro_started_at": None,
                "last_opened_at": None,
                "open_count": 0,
                "notes": "",
            },
        },
    }


def _normalize_state(raw: Any) -> dict[str, Any]:
    """把读到的 JSON 归一化为固定结构（只补齐/收敛字段，不丢掉已有值）。"""
    if not isinstance(raw, dict):
        raise ValueError("state.json 根节点必须是 JSON 对象")
    defaults = default_state()
    state: dict[str, Any] = dict(raw)
    if not isinstance(state.get("proxy_host"), str) or not state.get("proxy_host"):
        state["proxy_host"] = defaults["proxy_host"]
    try:
        state["proxy_port"] = int(state.get("proxy_port", defaults["proxy_port"]))
    except (TypeError, ValueError, OverflowError):
        state["proxy_port"] = defaults["proxy_port"]
    raw_slots = state.get("slots")
    slots_raw: dict[str, Any] = raw_slots if isinstance(raw_slots, dict) else {}
    slots: dict[str, Any] = {}
    for sid in SLOT_IDS:
        base = dict(defaults["slots"][sid])
        cur = slots_raw.get(sid)
        if isinstance(cur, dict):
            for key in base:
                if key in cur:
                    base[key] = cur[key]
        # 类型收敛
        base["open_count"] = int(base.get("open_count") or 0) if str(base.get("open_count") or 0).lstrip("-").isdigit() else 0
        for key in ("created_at", "pro_started_at", "last_opened_at"):
            if base.get(key) == "":
                base[key] = None
        slots[sid] = base
    state["slots"] = slots
    return state


def load_state() -> dict[str, Any]:
    """读取 state.json；不存在则按默认初始化并落盘。损坏时抛错（fail-closed，不覆盖）。"""
    with STATE_LOCK:
        if not STATE_FILE.exists():
            state = default_state()
            save_state(state)
            return state
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _normalize_state(raw)


def save_state(state: dict[str, Any]) -> None:
    """原子写入：同目录临时文件 → flush+fsync → os.replace。"""
    with STATE_LOCK:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(STATE_FILE.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, STATE_FILE)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


# =====================================================================
# 日期与派生天数
# =====================================================================
def parse_iso_date(value: Any) -> Optional[date]:
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if not _DATE_RE.match(s):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _iso_after_days(start: date, days: int) -> Optional[str]:
    try:
        return (start + timedelta(days=days)).isoformat()
    except OverflowError:
        return None


def _enrich_slot(slot_id: str, slot: dict[str, Any], today: date) -> dict[str, Any]:
    out = dict(slot)
    out["slot_id"] = slot_id
    profile_dir = out.get("profile_dir") or ""
    out["profile_exists"] = bool(profile_dir) and os.path.isdir(profile_dir)

    if slot_id == "slot_a":
        start = parse_iso_date(out.get("pro_started_at")) or parse_iso_date(out.get("created_at"))
        if start is not None:
            elapsed = max(0, (today - start).days)
            ready = elapsed >= SLOT_A_CASHOUT_DAY
            out["elapsed_days"] = elapsed
            out["days_left_to_4weeks"] = max(0, SLOT_A_CYCLE_DAYS - elapsed)
            out["week4_cashout_ready"] = ready
            out["progress_pct_4weeks"] = round(min(elapsed, SLOT_A_CYCLE_DAYS) / SLOT_A_CYCLE_DAYS * 100, 1)
            out["week4_ready_date"] = _iso_after_days(start, SLOT_A_CASHOUT_DAY)
            out["cycle_end_date"] = _iso_after_days(start, SLOT_A_CYCLE_DAYS)
            out["cashout_badge"] = "第 4 周：可安全出 API 赠金" if ready else None
        else:
            out["elapsed_days"] = None
            out["days_left_to_4weeks"] = None
            out["week4_cashout_ready"] = False
            out["progress_pct_4weeks"] = 0.0
            out["week4_ready_date"] = None
            out["cycle_end_date"] = None
            out["cashout_badge"] = None
    else:
        start = parse_iso_date(out.get("created_at"))
        if start is not None:
            days = max(0, (today - start).days)
            ready = days >= SLOT_B_NURTURE_DAYS
            out["nurture_days"] = days
            out["days_left_to_nurture"] = max(0, SLOT_B_NURTURE_DAYS - days)
            out["nurture_ready"] = ready
            out["progress_pct_nurture"] = round(min(days, SLOT_B_NURTURE_DAYS) / SLOT_B_NURTURE_DAYS * 100, 1)
            out["nurture_ready_date"] = _iso_after_days(start, SLOT_B_NURTURE_DAYS)
            out["nurture_badge"] = "已养满：可随时接班" if ready else None
        else:
            out["nurture_days"] = None
            out["days_left_to_nurture"] = None
            out["nurture_ready"] = False
            out["progress_pct_nurture"] = 0.0
            out["nurture_ready_date"] = None
            out["nurture_badge"] = None
    return out


def _err(status_code: int, message: str, **extra: Any) -> JSONResponse:
    content: dict[str, Any] = {"ok": False, "error": message}
    content.update(extra)
    return JSONResponse(status_code=status_code, content=content)


# =====================================================================
# 代理探测 / 浏览器探测 / 启动命令
# =====================================================================
def probe_tcp(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        port_i = int(port)
    except (TypeError, ValueError, OverflowError):
        return False
    if port_i < 1 or port_i > 65535:
        return False
    try:
        with socket.create_connection((host, port_i), timeout=timeout):
            return True
    except (OSError, ValueError, OverflowError):
        return False


def detect_browser() -> tuple[Optional[str], Optional[str]]:
    """返回 (可执行文件路径, 'chrome'|'edge')；优先 Chrome，没有则 Edge。"""
    for p in CHROME_CANDIDATES:
        if os.path.isfile(p):
            return p, "chrome"
    for p in EDGE_CANDIDATES:
        if os.path.isfile(p):
            return p, "edge"
    return None, None


def build_launch_command(browser_path: str, profile_dir: str, proxy_host: str, proxy_port: int) -> list[str]:
    """构造隔离启动命令；显式绑定本地代理，避免新 profile 回退直连。"""
    host = str(proxy_host).strip() or _DEFAULT_PROXY_HOST
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    proxy_url = f"http://{host}:{int(proxy_port)}"
    return [
        browser_path,
        f"--user-data-dir={profile_dir}",
        f"--proxy-server={proxy_url}",
        "--no-first-run",
        "--no-default-browser-check",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        CHATGPT_URL,
    ]


def default_launcher(cmd: list[str]) -> subprocess.Popen:
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )


# 可被自测替换的注入点
LAUNCHER: Callable[[list[str]], Any] = default_launcher


# =====================================================================
# Codex 白名单清理
# =====================================================================
def _safe_child(base_dir: str, name: str) -> str:
    """路径规范化校验：name 必须是单层文件名，结果必须严格等于 base/name。"""
    if not isinstance(name, str) or not name or name in (".", ".."):
        raise ValueError(f"非法白名单条目: {name!r}")
    if "/" in name or "\\" in name or ":" in name or os.path.basename(name) != name:
        raise ValueError(f"非法白名单条目（不允许路径分隔符/盘符）: {name!r}")
    base = os.path.abspath(os.path.normpath(str(base_dir)))
    target = os.path.abspath(os.path.normpath(os.path.join(base, name)))
    expected = os.path.normcase(target)
    if os.path.normcase(os.path.dirname(target)) != os.path.normcase(base):
        raise ValueError(f"路径规范化校验失败: {target!r} 不是 {base!r} 的直接子项")
    if expected == os.path.normcase(base):
        raise ValueError("白名单目标不能等于根目录本身")
    return target


def build_clean_targets(codex_root: Optional[str] = None, codex_app_dir: Optional[str] = None) -> list[dict[str, Any]]:
    """生成固定 14 项白名单目标：13 项在 .codex 下 + 1 项 %APPDATA%\\Codex\\web。"""
    root = os.path.abspath(os.path.normpath(str(codex_root or CODEX_ROOT)))
    app_dir = os.path.abspath(os.path.normpath(str(codex_app_dir or CODEX_ROAMING_DIR)))
    targets: list[dict[str, Any]] = []
    for name in CODEX_FILE_NAMES:
        targets.append({"name": name, "root": root, "path": _safe_child(root, name), "expected": "file"})
    for name in CODEX_DIR_NAMES:
        targets.append({"name": name, "root": root, "path": _safe_child(root, name), "expected": "dir"})
    targets.append({
        "name": CODEX_WEB_NAME,
        "root": app_dir,
        "path": _safe_child(app_dir, CODEX_WEB_NAME),
        "expected": "dir",
        "label": r"%APPDATA%\Codex\web",
    })
    return targets


_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _is_junction(path: str) -> bool:
    """识别 Windows 目录联接点（Python 3.11 无 os.path.isjunction，用 lstat 重解析标记判断）。"""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT


def _entry_kind(path: str) -> Optional[str]:
    if not os.path.lexists(path):
        return None
    if _is_junction(path):
        return "junction"
    if os.path.islink(path):
        return "symlink"
    if os.path.isdir(path):
        return "dir"
    return "file"


def _entry_size(path: str, kind: Optional[str]) -> Optional[int]:
    if kind != "file":
        return None
    try:
        return os.lstat(path).st_size
    except OSError:
        return None


def _describe(path: str, kind: str) -> dict[str, Any]:
    return {
        "is_dir": kind in ("dir", "junction"),
        "type": kind,
        "size": _entry_size(path, kind),
    }


def scan_codex_residue(codex_root: Optional[str] = None, codex_app_dir: Optional[str] = None) -> list[dict[str, Any]]:
    """只列出当前存在的白名单目标。"""
    items: list[dict[str, Any]] = []
    for t in build_clean_targets(codex_root, codex_app_dir):
        p = t["path"]
        kind = _entry_kind(p)
        if kind is None:
            continue
        item: dict[str, Any] = {"path": p, "name": t["name"], "root": t["root"], "expected": t["expected"]}
        item.update(_describe(p, kind))
        items.append(item)
    return items


def _rmtree_onerror(func: Any, path: str, exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        raise exc_info[1] from None


def _remove_entry(path: str) -> None:
    """删除单个白名单目标；链接/联接点只删链接本身，不跟随。"""
    kind = _entry_kind(path)
    if kind is None:
        return
    if kind == "junction":
        os.rmdir(path)
    elif kind == "symlink":
        os.unlink(path)
    elif kind == "dir":
        shutil.rmtree(path, onerror=_rmtree_onerror)
    else:
        try:
            os.remove(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.remove(path)


def clean_codex(dry_run: bool = True, codex_root: Optional[str] = None, codex_app_dir: Optional[str] = None) -> dict[str, Any]:
    """按固定白名单扫描 / 删除。dry_run=True 只列存在项；False 逐项删除并核验。"""
    targets = build_clean_targets(codex_root, codex_app_dir)

    if dry_run:
        items: list[dict[str, Any]] = []
        for t in targets:
            p = t["path"]
            kind = _entry_kind(p)
            if kind is None:
                continue
            item: dict[str, Any] = {"path": p, "name": t["name"], "root": t["root"], "expected": t["expected"]}
            item.update(_describe(p, kind))
            items.append(item)
        return {"ok": True, "dry_run": True, "count": len(items), "items": items}

    results: list[dict[str, Any]] = []
    for t in targets:
        p = t["path"]
        base_res = {"path": p, "name": t["name"], "root": t["root"]}
        # 删除前再次做路径规范化校验（防注入 / 防状态被篡改）
        try:
            recheck = _safe_child(t["root"], t["name"])
        except ValueError as e:
            results.append({**base_res, "is_dir": False, "type": None, "size": None, "status": "failed", "reason": f"路径规范化校验失败: {e}"})
            continue
        if os.path.normcase(recheck) != os.path.normcase(p):
            results.append({**base_res, "is_dir": False, "type": None, "size": None, "status": "failed", "reason": "路径规范化校验失败"})
            continue

        kind = _entry_kind(p)
        if kind is None:
            results.append({**base_res, "is_dir": False, "type": None, "size": None, "status": "absent", "reason": None})
            continue
        desc = _describe(p, kind)
        try:
            _remove_entry(p)
        except Exception as e:  # noqa: BLE001 - 记录真实原因
            results.append({**base_res, **desc, "status": "failed", "reason": f"{type(e).__name__}: {e}"})
            continue
        if os.path.lexists(p):
            results.append({**base_res, **desc, "status": "failed", "reason": "删除后核验仍存在"})
        else:
            results.append({**base_res, **desc, "status": "deleted", "reason": None})

    deleted = sum(1 for r in results if r["status"] == "deleted")
    absent = sum(1 for r in results if r["status"] == "absent")
    failed = sum(1 for r in results if r["status"] == "failed")
    return {
        "ok": failed == 0,
        "dry_run": False,
        "count": len(targets),
        "deleted": deleted,
        "absent": absent,
        "failed": failed,
        "results": results,
    }


# =====================================================================
# Chrome/Edge 进程占用检查（PowerShell CIM 查命令行）
# =====================================================================
def _query_process_command_lines() -> list[tuple[int, str]]:
    if os.name != "nt":
        raise RuntimeError("仅支持在 Windows 上检查进程占用")
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
        "ForEach-Object { \"{0}`t{1}\" -f $_.ProcessId, (($_.CommandLine -replace \"`r|`n\", ' ')) }"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise RuntimeError(f"PowerShell 进程查询失败 (rc={completed.returncode}): {(completed.stderr or '').strip()[:300]}")
    out: list[tuple[int, str]] = []
    for line in (completed.stdout or "").splitlines():
        line = line.lstrip("\ufeff")
        if "\t" not in line:
            continue
        pid_s, _, cmdline = line.partition("\t")
        try:
            pid = int(pid_s.strip())
        except ValueError:
            continue
        out.append((pid, cmdline))
    return out


def _strip_windows_verbatim_prefix(path: str) -> str:
    r"""去掉 Windows \\?\ / \\?\UNC\ verbatim 前缀，得到可比较的常规路径拼写。"""
    p = path
    lower = p.lower()
    if lower.startswith("\\\\?\\unc\\"):
        return "\\\\" + p[8:]
    if lower.startswith("\\\\?\\"):
        return p[4:]
    return p


def canonicalize_path_for_identity(path: str) -> str:
    r"""按 Windows 文件命名语义规范化路径拼写。

    `os.path.normpath` 不会去末尾点/空格，也不理解 `\?\` verbatim 前缀；
    这些写法在正常（非 verbatim）Windows 文件 API 下会解析到同一目录。
    删除边界和进程占用匹配必须使用这个身份形式，否则字符串比较会被绕过。
    """
    p = str(path)
    if len(p) >= 2 and p[0] == p[-1] == '"':
        p = p[1:-1]
    if os.name == "nt":
        p = p.replace("/", chr(92))
    p = _strip_windows_verbatim_prefix(p)
    p = os.path.normpath(p)
    drive, rest = os.path.splitdrive(p)
    parts = []
    for part in rest.split(os.sep):
        if part not in ("", ".", ".."):
            part = part.rstrip(" .")
        parts.append(part)
    return drive + os.sep.join(parts)


def _path_identity_key(path: str) -> str:
    return os.path.normcase(canonicalize_path_for_identity(path))


_USER_DATA_DIR_RE = re.compile(r"--user-data-dir(?:=|\s+)(\"[^\"]+\"|\S+)", re.IGNORECASE)


def find_processes_using_path(path: str, provider: Optional[Callable[[], list[tuple[int, str]]]] = None) -> list[dict[str, Any]]:
    """按进程命令行是否使用 profile 路径判断占用（边界匹配，OpenAI_Pro_New 不误配 OpenAI_Pro_New2）。"""
    if not path:
        return []
    getter = provider or _query_process_command_lines
    procs = getter()
    target = canonicalize_path_for_identity(path)
    target_key = os.path.normcase(target)
    boundary_chars = {" ", chr(9), chr(13), chr(10), chr(34), chr(39), "/", chr(92)}
    hits: list[dict[str, Any]] = []
    seen: set[int] = set()
    for pid, cmdline in procs:
        if not cmdline or pid in seen:
            continue
        normalized = os.path.normcase(cmdline)
        exact_arg_hit = False
        for match in _USER_DATA_DIR_RE.finditer(cmdline):
            candidate_key = _path_identity_key(match.group(1))
            if candidate_key == target_key or candidate_key.startswith(target_key + os.sep):
                exact_arg_hit = True
                break
        substring_hit = False
        pos = normalized.find(target_key)
        if pos >= 0:
            end = pos + len(target_key)
            substring_hit = end == len(normalized) or normalized[end] in boundary_chars
        if exact_arg_hit or substring_hit:
            seen.add(pid)
            hits.append({"pid": pid, "command_line": " ".join(cmdline.split())})
    return hits


PROCESS_PROVIDER: Callable[[], list[tuple[int, str]]] = _query_process_command_lines


# =====================================================================
# 退役 / 扶正 安全校验
# =====================================================================
# 禁止整目录删除的路径：精确匹配的根，以及整棵子树都禁止的前缀（大小写不敏感）。
# 不硬编码用户名：按当前用户 home 与各盘符镜像动态构建。
def _build_delete_guard_sets() -> tuple[set[str], set[str]]:
    def norm(p: str) -> str:
        return os.path.normcase(os.path.normpath(p))

    user_name = Path.home().name
    system_drive = os.environ.get("SystemDrive", "C:").rstrip("\\").upper()
    exact: set[str] = set()
    trees: set[str] = set()
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive_root = f"{letter}:\\"
        if not os.path.exists(drive_root):
            continue
        exact.add(norm(drive_root))
        for sysname in ("Windows", "Program Files", "Program Files (x86)"):
            p = os.path.join(drive_root, sysname)
            if os.path.exists(p):
                exact.add(norm(p))
                trees.add(norm(p))
        users_dir = os.path.join(drive_root, "Users")
        if not os.path.isdir(users_dir):
            continue
        exact.add(norm(users_dir))
        if letter == system_drive:
            trees.add(norm(users_dir))   # 系统盘的 C:\Users 整棵子树禁止删
        mirror = os.path.join(users_dir, user_name)
        exact.add(norm(mirror))
        for sub in ("Desktop", "Documents", "Downloads", "AppData", "AppData\\Roaming", "AppData\\Local"):
            exact.add(norm(os.path.join(mirror, sub)))
        for sub in ("Desktop", "Documents", ".codex"):
            trees.add(norm(os.path.join(mirror, sub)))
    for guarded in (str(CODEX_ROOT), os.path.normpath(CLEAN_BROWSER_DIR)):
        exact.add(norm(guarded))
    trees.add(norm(str(CODEX_ROOT)))
    return exact, trees


_FORBIDDEN_DELETE_EXACT, _FORBIDDEN_DELETE_TREES = _build_delete_guard_sets()


def validate_profile_dir_for_delete(profile_dir: Any, other_profile_dirs: Optional[list[str]] = None) -> str:
    """校验 slot_a 的 profile_dir 是否可以被整目录删除；不合法抛 ValueError。"""
    if not isinstance(profile_dir, str) or not profile_dir.strip():
        raise ValueError("slot_a.profile_dir 为空，拒绝删除")
    norm = canonicalize_path_for_identity(profile_dir)
    if not os.path.isabs(norm):
        raise ValueError(f"slot_a.profile_dir 不是绝对路径，拒绝删除: {profile_dir!r}")
    low = os.path.normcase(norm)
    parts = Path(norm).parts
    if len(parts) < 3:
        raise ValueError(f"slot_a.profile_dir 层级过浅，拒绝删除: {norm}")

    # 删除采用白名单边界，而不是依赖永远写不全的黑名单：
    # profile 必须是 CLEAN_BROWSER_DIR 的直接子目录；项目目录显式排除。
    app_dir_low = os.path.normcase(os.path.normpath(str(BASE_DIR)))
    if low == app_dir_low or low.startswith(app_dir_low + os.sep):
        raise ValueError(f"slot_a.profile_dir 指向应用项目目录，拒绝删除: {norm}")
    clean_root = os.path.abspath(os.path.normpath(CLEAN_BROWSER_DIR))
    clean_root_low = os.path.normcase(clean_root)
    rel = os.path.relpath(norm, clean_root)
    if low == clean_root_low or rel.startswith(".." + os.sep) or rel == ".." or os.path.isabs(rel):
        raise ValueError(f"slot_a.profile_dir 不在 {clean_root} 内，拒绝删除: {norm}")
    if os.path.dirname(rel):
        raise ValueError(f"slot_a.profile_dir 必须是 {clean_root} 的直接子目录，拒绝删除: {norm}")

    if low in _FORBIDDEN_DELETE_EXACT:
        raise ValueError(f"slot_a.profile_dir 指向受保护目录，拒绝删除: {norm}")
    for tree in _FORBIDDEN_DELETE_TREES:
        if low == tree or low.startswith(tree + os.sep):
            raise ValueError(f"slot_a.profile_dir 位于受保护目录树下，拒绝删除: {norm}")
    for other in (other_profile_dirs or []):
        if not other:
            continue
        o = os.path.normcase(os.path.normpath(other))
        if low == o or o.startswith(low + os.sep):
            raise ValueError(f"slot_a.profile_dir 与其它槽位目录重叠（{other}），拒绝删除")
    if os.path.lexists(norm):
        kind = _entry_kind(norm)
        if kind in ("junction", "symlink"):
            raise ValueError(f"slot_a.profile_dir 是链接/联接点（{kind}），拒绝删除")
    return norm


def _next_clean_profile_dir(today: date, taken: Optional[list[str]] = None) -> str:
    taken_norm = {os.path.normcase(os.path.normpath(t)) for t in (taken or []) if t}
    base_name = f"OpenAI_Pro_Slot_{today.strftime('%Y%m%d')}"
    for idx in range(1, 1000):
        name = base_name if idx == 1 else f"{base_name}_{idx}"
        candidate = os.path.join(CLEAN_BROWSER_DIR, name)
        if os.path.normcase(os.path.normpath(candidate)) in taken_norm:
            continue
        if not os.path.lexists(candidate):
            return candidate
    raise RuntimeError("无法分配新的干净 profile 目录名")


# =====================================================================
# FastAPI 应用
# =====================================================================
@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _app.state.started_at = datetime.now().isoformat(timespec="seconds")
    load_state()  # 文件不存在时按默认初始化
    yield


app = FastAPI(title="GPT-1Plus1-Manager", version=APP_VERSION, lifespan=_lifespan)

# 本地服务防护：Host 必须是 localhost/127.0.0.1/::1，且所有非安全方法必须带
# 自定义头。HTML 表单和跨站 fetch 无法静默伪造该头；DNS rebinding 会因 Host 不匹配被拒绝。
LOCAL_API_HEADER = "x-gpt-manager-request"
LOCAL_API_HEADER_VALUE = "1"
_LOCAL_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _host_header_is_local(host_header: Optional[str]) -> bool:
    if not host_header:
        return False
    host = host_header.strip()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return False
        hostname = host[1:end]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return hostname.lower() in _LOCAL_HOSTNAMES


@app.middleware("http")
async def local_api_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if not _host_header_is_local(request.headers.get("host")):
        return JSONResponse(status_code=403, content={"ok": False, "error": "只允许通过 127.0.0.1 / localhost 访问本服务"})
    if request.method.upper() not in _SAFE_METHODS and request.headers.get(LOCAL_API_HEADER) != LOCAL_API_HEADER_VALUE:
        return JSONResponse(status_code=403, content={"ok": False, "error": "缺少本机控制台请求头，已阻止跨站调用"})
    return await call_next(request)


@app.get("/")
def index() -> Response:
    if not INDEX_FILE.is_file():
        return JSONResponse(status_code=500, content={"ok": False, "error": f"前端文件缺失: {INDEX_FILE}"})
    return FileResponse(str(INDEX_FILE), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    state = load_state()
    today = date.today()
    host = state.get("proxy_host", _DEFAULT_PROXY_HOST)
    port = int(state.get("proxy_port", _DEFAULT_PROXY_PORT))
    proxy_alive = probe_tcp(host, port)
    chrome_path, chrome_source = detect_browser()
    residue = scan_codex_residue()

    resp: dict[str, Any] = dict(state)
    resp["slots"] = {sid: _enrich_slot(sid, state["slots"][sid], today) for sid in SLOT_IDS}
    resp.update({
        "app_version": APP_VERSION,
        "today": today.isoformat(),
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "proxy_alive": proxy_alive,
        "proxy_addr": f"{host}:{port}",
        "chrome_path": chrome_path,
        "chrome_source": chrome_source,
        "codex_residue_files": [i["path"] for i in residue],
        "codex_residue_items": residue,
        "codex_residue_count": len(residue),
        "slot_a_week4_ready": resp["slots"]["slot_a"]["week4_cashout_ready"],
        "slot_b_nurture_ready": resp["slots"]["slot_b"]["nurture_ready"],
    })
    return resp


@app.post("/api/slot/{slot_id}/update")
def api_slot_update(slot_id: str, body: Annotated[Optional[dict[str, Any]], Body()] = None) -> Any:
    if slot_id not in SLOT_IDS:
        return _err(404, f"未知槽位 {slot_id}（只允许 slot_a / slot_b）")
    if not isinstance(body, dict):
        return _err(400, "请求体必须是 JSON 对象")
    if "profile_dir" in body:
        return _err(400, "profile_dir 不允许通过本接口修改")

    updates: dict[str, Any] = {}
    if "label" in body:
        v = body["label"]
        if not isinstance(v, str) or not v.strip():
            return _err(400, "label 必须是非空字符串")
        if len(v.strip()) > 80:
            return _err(400, "label 过长（最多 80 字符）")
        updates["label"] = v.strip()
    if "status" in body:
        v = body["status"]
        if not isinstance(v, str) or v not in ALLOWED_STATUSES:
            return _err(400, f"status 只允许: {', '.join(ALLOWED_STATUSES)}")
        updates["status"] = v
    for key in ("created_at", "pro_started_at"):
        if key in body:
            v = body[key]
            if v is None or v == "":
                updates[key] = None
            else:
                if not isinstance(v, str) or not _DATE_RE.match(v.strip()):
                    return _err(400, f"{key} 必须是 YYYY-MM-DD 或 null")
                try:
                    parsed_date = datetime.strptime(v.strip(), "%Y-%m-%d").date()
                except ValueError:
                    return _err(400, f"{key} 不是合法日期: {v}")
                if parsed_date < MIN_SLOT_DATE or parsed_date > MAX_SLOT_DATE:
                    return _err(400, f"{key} 超出允许范围 {MIN_SLOT_DATE.isoformat()}..{MAX_SLOT_DATE.isoformat()}: {v}")
                updates[key] = v.strip()
    if "notes" in body:
        v = body["notes"]
        if v is None:
            v = ""
        if not isinstance(v, str):
            return _err(400, "notes 必须是字符串")
        if len(v) > 500:
            return _err(400, "notes 过长（最多 500 字符）")
        updates["notes"] = v

    with STATE_LOCK:
        state = load_state()
        slot = state["slots"][slot_id]
        slot.update(updates)
        save_state(state)
        enriched = _enrich_slot(slot_id, slot, date.today())
    return {"ok": True, "slot_id": slot_id, "updated_fields": sorted(updates.keys()), "slot": enriched, "state": state}


@app.post("/api/slot/{slot_id}/launch")
def api_slot_launch(slot_id: str) -> Any:
    if slot_id not in SLOT_IDS:
        return _err(404, f"未知槽位 {slot_id}（只允许 slot_a / slot_b）")
    with STATE_LOCK:
        state = load_state()
        host = state.get("proxy_host", _DEFAULT_PROXY_HOST)
        port = int(state.get("proxy_port", _DEFAULT_PROXY_PORT))
        if not probe_tcp(host, port):
            return _err(409, f"代理 {host}:{port} 未运行，已阻止启动以防直连泄露 IP", proxy_alive=False)
        browser, source = detect_browser()
        if not browser:
            return _err(500, "未找到 Chrome 或 Edge 可执行文件，无法启动")
        slot = state["slots"][slot_id]
        profile_dir = slot.get("profile_dir")
        if not isinstance(profile_dir, str) or not profile_dir.strip():
            return _err(400, f"{slot_id}.profile_dir 未配置，无法启动")
        profile_dir = os.path.normpath(profile_dir)
        try:
            os.makedirs(profile_dir, exist_ok=True)
        except OSError as e:
            return _err(500, f"创建隔离目录失败: {e}")
        if not os.path.isdir(profile_dir):
            return _err(500, f"隔离目录不可用（不是目录）: {profile_dir}")

        cmd = build_launch_command(browser, profile_dir, host, port)
        try:
            proc = LAUNCHER(cmd)
        except Exception as e:  # noqa: BLE001
            return _err(500, f"启动浏览器失败: {type(e).__name__}: {e}", command=cmd)
        slot["last_opened_at"] = datetime.now().isoformat(timespec="seconds")
        slot["open_count"] = int(slot.get("open_count") or 0) + 1
        save_state(state)
        return {
            "ok": True,
            "slot_id": slot_id,
            "pid": getattr(proc, "pid", None),
            "browser": browser,
            "browser_source": source,
            "command": cmd,
            "command_line": subprocess.list2cmdline(cmd),
            "slot": _enrich_slot(slot_id, slot, date.today()),
        }


@app.post("/api/codex/clean")
def api_codex_clean(body: Annotated[Optional[dict[str, Any]], Body()] = None) -> Any:
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return _err(400, "请求体必须是 JSON 对象")
    dry_run = body.get("dry_run", True)
    if not isinstance(dry_run, bool):
        return _err(400, "dry_run 必须是布尔值 true / false")
    with CLEAN_LOCK:
        result = clean_codex(dry_run=dry_run)
    return result


@app.post("/api/slot/retire-and-promote")
def api_retire_and_promote(body: Annotated[Optional[dict[str, Any]], Body()] = None) -> Any:
    if not isinstance(body, dict) or body.get("confirm") is not True:
        return _err(400, "需要 confirm=true 二次确认", steps=[])
    with STATE_LOCK:
        return _retire_and_promote_impl()


def _retire_and_promote_impl() -> JSONResponse:
    today = date.today()
    today_iso = today.isoformat()
    state = load_state()
    slots = state["slots"]
    a = slots["slot_a"]
    b = slots["slot_b"]
    steps: list[dict[str, Any]] = []

    def add(step: str, ok: bool, detail: str, **extra: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {"step": step, "ok": ok, "detail": detail}
        entry.update(extra)
        steps.append(entry)
        return entry

    dir_a_raw = a.get("profile_dir") or ""
    dir_b_raw = b.get("profile_dir") or ""
    b_non_empty = (b.get("status") != "empty") or (bool(b.get("profile_dir")) and bool(b.get("created_at")))

    # 1) 在任何不可逆删除前，先完成 slot_a / slot_b 与新备用目录的全部可失败校验。
    try:
        dir_a = validate_profile_dir_for_delete(dir_a_raw, other_profile_dirs=[dir_b_raw])
    except ValueError as e:
        add("validate_slot_a_profile", False, str(e))
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e), "steps": steps, "state": state})
    add("validate_slot_a_profile", True, f"待处理目录: {dir_a}")

    planned_new_b_dir: Optional[str] = None
    if b_non_empty:
        try:
            if not isinstance(dir_b_raw, str) or not dir_b_raw.strip() or not os.path.isabs(dir_b_raw):
                raise ValueError("slot_b.profile_dir 不是有效绝对路径，拒绝扶正")
            dir_b = os.path.normpath(dir_b_raw)
            dir_a_low = os.path.normcase(dir_a)
            dir_b_low = os.path.normcase(dir_b)
            if dir_a_low == dir_b_low or dir_a_low.startswith(dir_b_low + os.sep) or dir_b_low.startswith(dir_a_low + os.sep):
                raise ValueError("slot_a 与 slot_b 的 profile_dir 重叠，拒绝扶正")
            if parse_iso_date(b.get("created_at")) is None:
                raise ValueError("slot_b.created_at 缺失或不是合法日期，拒绝扶正")
            kind_b = _entry_kind(dir_b)
            if kind_b is None:
                raise ValueError(f"slot_b.profile_dir 不存在，拒绝把空/新目录扶正为主力号: {dir_b}")
            if kind_b in ("junction", "symlink"):
                raise ValueError(f"slot_b.profile_dir 是链接/联接点（{kind_b}），拒绝扶正")
            if kind_b != "dir":
                raise ValueError(f"slot_b.profile_dir 不是目录，拒绝扶正: {dir_b}")
            planned_new_b_dir = _next_clean_profile_dir(today, taken=[dir_b])
        except (ValueError, RuntimeError) as e:
            msg = str(e)
            add("validate_slot_b_profile", False, msg)
            return JSONResponse(status_code=400, content={"ok": False, "error": msg, "steps": steps, "state": state})
        add("validate_slot_b_profile", True, f"备用号目录可用于扶正: {dir_b}", planned_new_slot_b_profile_dir=planned_new_b_dir)
    else:
        add("validate_slot_b_profile", True, "slot_b 为空，无需扶正校验", promoted=False)

    # 2) 检查 Chrome/Edge 进程是否占用 slot_a 的 profile_dir
    try:
        hits = find_processes_using_path(dir_a, provider=PROCESS_PROVIDER)
    except Exception as e:  # noqa: BLE001
        msg = f"无法检查 Chrome 进程占用，已中止: {e}"
        add("check_profile_in_use", False, msg)
        return JSONResponse(status_code=500, content={"ok": False, "error": msg, "steps": steps, "state": state})
    if hits:
        pids = ", ".join(str(h["pid"]) for h in hits)
        add("check_profile_in_use", False, f"检测到 {len(hits)} 个浏览器进程正在使用该目录 (PID: {pids})", processes=hits)
        return JSONResponse(status_code=409, content={"ok": False, "error": "请先关闭该窗口", "steps": steps, "state": state})
    add("check_profile_in_use", True, "未发现占用该 profile 的 Chrome / Edge 进程")

    # 3) 先执行 Codex 精准清理：清理失败时不销毁 slot_a，避免不可逆半成品。
    with CLEAN_LOCK:
        clean_res = clean_codex(dry_run=False)
    clean_ok = bool(clean_res.get("ok")) and clean_res.get("failed", 0) == 0
    add(
        "codex_clean",
        clean_ok,
        f"deleted={clean_res.get('deleted', 0)}, absent={clean_res.get('absent', 0)}, failed={clean_res.get('failed', 0)}",
        result=clean_res,
    )
    if not clean_ok:
        msg = "Codex 指纹清理存在失败项，已中止退役；slot_a 未删除、slot_b 未扶正"
        return JSONResponse(status_code=500, content={"ok": False, "error": msg, "steps": steps, "state": state})

    # 4) 删除 slot_a 的 profile_dir 整个目录
    try:
        if not os.path.lexists(dir_a):
            add("delete_slot_a_profile", True, f"目录不存在，无需删除: {dir_a}", status="absent", path=dir_a)
        else:
            _remove_entry(dir_a)
            if os.path.lexists(dir_a):
                raise OSError("删除后目录仍然存在")
            add("delete_slot_a_profile", True, f"已删除整个目录: {dir_a}", status="deleted", path=dir_a)
    except Exception as e:  # noqa: BLE001
        msg = f"删除 slot_a profile 目录失败: {type(e).__name__}: {e}"
        add("delete_slot_a_profile", False, msg, path=dir_a)
        save_state(state)
        return JSONResponse(status_code=500, content={"ok": False, "error": msg, "steps": steps, "state": state})

    # 5) 扶正 slot_b（如非空）或仅标记 slot_a 退役
    if b_non_empty:
        old_b = dict(b)
        a["label"] = old_b.get("label") or a.get("label") or "当前 Pro 主力号"
        a["profile_dir"] = old_b.get("profile_dir")
        a["status"] = "active_pro"
        a["created_at"] = old_b.get("created_at")
        a["pro_started_at"] = today_iso
        a["last_opened_at"] = old_b.get("last_opened_at")
        a["open_count"] = int(old_b.get("open_count") or 0)
        a["notes"] = old_b.get("notes") or ""
        new_b_dir = planned_new_b_dir or _next_clean_profile_dir(today, taken=[a["profile_dir"] or ""])
        slots["slot_b"] = {
            "label": DEFAULT_SLOT_B_LABEL,
            "profile_dir": new_b_dir,
            "status": "empty",
            "created_at": None,
            "pro_started_at": None,
            "last_opened_at": None,
            "open_count": 0,
            "notes": "",
        }
        add(
            "promote_slot_b",
            True,
            f"slot_b 已扶正为 slot_a（profile_dir={a['profile_dir']}, pro_started_at={today_iso}）；slot_b 已重置，新干净目录 {new_b_dir}",
            promoted=True,
            new_slot_b_profile_dir=new_b_dir,
        )
    else:
        a["status"] = "retired"
        a["pro_started_at"] = None
        add("promote_slot_b", True, "slot_b 为空（status=empty 且未设置 created_at），未执行扶正；slot_a 已标记为 retired", promoted=False)

    save_state(state)
    return JSONResponse(status_code=200, content={"ok": True, "steps": steps, "state": state})


@app.post("/api/shutdown")
def api_shutdown() -> Any:
    """请求经 app.py 入口启动的 uvicorn 优雅退出；内嵌/TestClient 场景明确拒绝。"""
    if _SERVER is None:
        return JSONResponse(status_code=503, content={"ok": False, "error": "服务不是经 app.py 入口启动，无法自停"})
    timer = threading.Timer(0.2, setattr, (_SERVER, "should_exit", True))
    timer.daemon = True
    timer.start()
    return {"ok": True}


# =====================================================================
# 入口
# =====================================================================
def _ensure_pythonw_streams() -> None:
    """pythonw.exe 下 sys.stdout/stderr 为 None；重定向到 logs/server.log 以免日志报错。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream: Any
    try:
        log_dir = BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stream = open(log_dir / "server.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


if __name__ == "__main__":
    _ensure_pythonw_streams()
    load_state()
    config = uvicorn.Config(app, host=SERVER_HOST, port=SERVER_PORT, log_level="info", access_log=False)
    server = uvicorn.Server(config)
    _SERVER = server
    server.run()

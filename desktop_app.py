"""GPT-1Plus1-Manager — 桌面端入口（单进程自包含：窗口即应用）。

启动流程：
  1. 命名 Mutex 单实例：已有桌面窗口 → 找到它并拉到前台 → 退出 0；找不到 → 直接退出 0。
  2. 探测 127.0.0.1:18990：
     * 端口被其它程序占用 → 记日志并退出 2，不硬闯
     * 已监听且 /api/status 是自家旧独立服务 → POST /api/shutdown 请它退出并等端口释放；停不掉退出 3
     * 未监听或旧服务已退出 → 本进程后台 daemon 线程起内嵌 uvicorn，本进程是唯一宿主
  3. 主线程用 pywebview 打开原生窗口（Edge WebView2）；pywebview 不可用/初始化失败时
     回退默认浏览器打开（写日志）。
  4. 窗口关闭或异常路径都在 finally 中停止内嵌服务、释放端口，随后进程退出。

由 pythonw.exe 启动时无控制台窗口；日志写 logs/desktop.log（uvicorn 的 stderr 走 app.py 的
_ensure_pythonw_streams → logs/server.log）。
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import app as A  # noqa: E402  复用 FastAPI app 与 _ensure_pythonw_streams

WINDOW_TITLE = "GPT-1Plus1-Manager"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 860
WINDOW_MIN_SIZE = (960, 640)
ICON_FILE = BASE_DIR / "app.ico"
LOG_FILE = BASE_DIR / "logs" / "desktop.log"

PROBE_TIMEOUT = 0.6
STATUS_TIMEOUT = 1.5
SERVER_START_TIMEOUT = 25.0
SERVER_STOP_TIMEOUT = 10.0

PROBE_DOWN = "down"
PROBE_OURS = "ours"
PROBE_FOREIGN = "foreign"

# 单实例：命名 Mutex（仅约束桌面窗口实例；独立 python app.py 服务会被先请求退出再由本进程接管）
MUTEX_NAME = r"Local\GPT1Plus1Manager.DesktopApp"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9

log = logging.getLogger("gpt_manager.desktop")

# 模块级持有 Mutex 句柄，直到进程结束（防止被 GC 回收/关闭）
_mutex_handle: Any = None


# =====================================================================
# 日志
# =====================================================================
def _setup_logging() -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    log.setLevel(logging.INFO)


# =====================================================================
# 单实例（命名 Mutex + 唤起已有窗口）
# =====================================================================
def acquire_single_instance() -> tuple[bool, bool]:
    """抢命名 Mutex。返回 (is_first, already_exists)；非 Windows 恒为 (True, False)。"""
    global _mutex_handle
    if os.name != "nt":
        return True, False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    if not handle:
        # 创建失败不阻塞启动（按首实例处理）
        return True, False
    _mutex_handle = handle
    return (not already), already


def focus_existing_window(title: str = WINDOW_TITLE) -> bool:
    """找到标题精确等于 title 的已有窗口 → 还原 + 置前。找不到返回 False。"""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]

    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True


# =====================================================================
# 服务探测（纯函数，便于 CI 单测）
# =====================================================================
def tcp_open(host: str, port: int, timeout: float = PROBE_TIMEOUT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def fetch_status(host: str, port: int, timeout: float = STATUS_TIMEOUT) -> Optional[dict[str, Any]]:
    """GET /api/status（http.client 直连，不走系统代理）。失败返回 None。"""
    conn: Optional[http.client.HTTPConnection] = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", "/api/status", headers={"Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return None
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError):
        return None
    finally:
        if conn is not None:
            conn.close()


def is_own_service(status: Optional[dict[str, Any]]) -> bool:
    """自家服务判定：/api/status 同时带 app_version 与 slots（dict）。"""
    return (
        isinstance(status, dict)
        and isinstance(status.get("app_version"), str)
        and bool(status.get("app_version"))
        and isinstance(status.get("slots"), dict)
    )


def probe(host: str = A.SERVER_HOST, port: int = A.SERVER_PORT) -> tuple[str, Optional[dict[str, Any]]]:
    """返回 (PROBE_DOWN, None) / (PROBE_OURS, status) / (PROBE_FOREIGN, None)。"""
    if not tcp_open(host, port):
        return PROBE_DOWN, None
    status = fetch_status(host, port)
    if is_own_service(status):
        return PROBE_OURS, status
    return PROBE_FOREIGN, None


def request_shutdown(host: str, port: int, timeout: float = 2.0) -> bool:
    """POST /api/shutdown（http.client 直连，不走系统代理）；仅 200 且 ok=true 视为已接受。"""
    conn: Optional[http.client.HTTPConnection] = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request(
            "POST",
            "/api/shutdown",
            body=b"",
            headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE, "Content-Length": "0"},
        )
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return False
        data = json.loads(raw.decode("utf-8"))
        return isinstance(data, dict) and data.get("ok") is True
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError):
        return False
    finally:
        if conn is not None:
            conn.close()


def wait_port_free(host: str, port: int, timeout: float = 5.0) -> bool:
    """每 0.1s 探测端口；超时仍开放返回 False。"""
    deadline = time.monotonic() + timeout
    while True:
        if not tcp_open(host, port, timeout=0.2):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))


# =====================================================================
# 内嵌 uvicorn（桌面进程唯一宿主）
# =====================================================================
def start_server(host: str = A.SERVER_HOST, port: int = A.SERVER_PORT) -> tuple[Any, threading.Thread]:
    """在 daemon 线程起 uvicorn.Server(Config(app))，等到 server.started 且端口可连。"""
    import uvicorn

    config = uvicorn.Config(A.app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="gpt-manager-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + SERVER_START_TIMEOUT
    while time.monotonic() < deadline:
        if getattr(server, "started", False) and tcp_open(host, port, timeout=0.3):
            return server, thread
        if not thread.is_alive():
            break
        time.sleep(0.1)

    server.should_exit = True
    thread.join(timeout=3.0)
    raise RuntimeError(f"内嵌 uvicorn 未能在 {SERVER_START_TIMEOUT:.0f}s 内于 {host}:{port} 就绪")


def stop_server(
    server: Any,
    thread: threading.Thread,
    host: str = A.SERVER_HOST,
    port: int = A.SERVER_PORT,
) -> bool:
    """通知内嵌 uvicorn 退出并等线程结束；返回是否已退出且端口释放。"""
    server.should_exit = True
    thread.join(timeout=SERVER_STOP_TIMEOUT)
    alive = thread.is_alive()
    released = False
    for _ in range(20):
        if not tcp_open(host, port, timeout=0.2):
            released = True
            break
        time.sleep(0.1)
    log.info("内嵌服务停止结果: thread_alive=%s port_released=%s", alive, released)
    return (not alive) and released


# =====================================================================
# 原生窗口（pywebview → Edge WebView2）
# =====================================================================
def _apply_window_icon(window: Any) -> None:
    """尽力把窗口/任务栏图标换成 app.ico（WinForms Icon）；失败仅记日志。"""
    log.info("窗口图标线程启动")
    if not ICON_FILE.is_file():
        return
    try:
        # func 线程先于 create_window 启动；先等窗口 Shown（纯 threading.Event.wait，不触碰 CLR），
        # 再多等片刻让 UI 线程走完 on_shown 里的 WebView.Focus()，避免与窗口初始化竞争。
        shown = getattr(getattr(window, "events", None), "shown", None)
        if shown is not None:
            shown.wait(10.0)
        time.sleep(0.3)
        native = getattr(window, "native", None)
        if native is None:
            log.warning("窗口 native 尚未就绪，跳过图标设置（任务栏图标回退为 pythonw 默认）")
            return
        from System import Func, Type
        from System.Drawing import Icon

        icon = Icon(str(ICON_FILE))

        def _set() -> None:
            native.Icon = icon

        try:
            # 在 UI 线程执行赋值（避免跨线程 SendMessage 与 WebView2 初始化互锁）
            native.Invoke(Func[Type](_set))
        except Exception:
            log.warning("Invoke 设置图标失败，改为直接赋值")
            _set()
        log.info("窗口图标已设置: %s", ICON_FILE)
    except Exception:
        log.exception("设置窗口图标失败（忽略，使用默认图标）")


def run_webview(url: str) -> bool:
    """打开原生窗口并阻塞到窗口关闭。pywebview 不可用/初始化失败返回 False。"""
    try:
        import webview
    except Exception:
        log.exception("导入 pywebview 失败，回退默认浏览器")
        return False
    try:
        window = webview.create_window(
            WINDOW_TITLE,
            url,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=WINDOW_MIN_SIZE,
            resizable=True,
            background_color="#0b1220",
        )
        webview.start(
            _apply_window_icon,
            (window,),
            gui="edgechromium",
            icon=str(ICON_FILE) if ICON_FILE.is_file() else None,
        )
        return True
    except Exception:
        log.exception("pywebview 初始化/运行失败，回退默认浏览器")
        return False


# =====================================================================
# 入口
# =====================================================================
def main() -> int:
    A._ensure_pythonw_streams()
    _setup_logging()
    host, port = A.SERVER_HOST, A.SERVER_PORT
    url = f"http://{host}:{port}/"
    log.info("desktop_app 启动 pid=%s exe=%s", os.getpid(), sys.executable)

    # 1) 单实例：已有桌面窗口 → 唤起并退出
    is_first, already = acquire_single_instance()
    if not is_first or already:
        focused = focus_existing_window(WINDOW_TITLE)
        log.info(
            "已有桌面实例在运行（mutex=%s），%s，退出 0",
            MUTEX_NAME,
            "已唤起已有窗口到前台" if focused else "未找到标题为 %s 的窗口" % WINDOW_TITLE,
        )
        return 0

    # 2) 探测并接管 18990：桌面进程永远是内嵌服务的唯一宿主
    state, status = probe(host, port)
    if state == PROBE_FOREIGN:
        log.error("端口 %s:%s 已被其它程序占用（/api/status 非 GPT-1Plus1-Manager），退出 2", host, port)
        return 2
    if state == PROBE_OURS:
        version = status.get("app_version") if isinstance(status, dict) else None
        log.info("检测到已有 GPT-1Plus1-Manager 独立服务（app_version=%s），请求其退出并等待端口释放", version)
        if not request_shutdown(host, port) or not wait_port_free(host, port, timeout=5.0):
            log.error("已有 GPT-1Plus1-Manager 服务未能退出或端口 %s:%s 未释放，退出 3", host, port)
            return 3
        log.info("已有服务已退出，端口 %s:%s 已释放，由本进程接管", host, port)
    else:
        log.info("端口 %s:%s 未监听，启动内嵌 uvicorn 服务", host, port)

    server: Any = None
    thread: Optional[threading.Thread] = None
    try:
        try:
            server, thread = start_server(host, port)
        except Exception:
            log.exception("内嵌服务启动失败，退出")
            return 1
        log.info("内嵌服务已就绪 pid=%s addr=%s:%s", os.getpid(), host, port)

        # 3) 原生窗口（主线程阻塞）
        ok = run_webview(url)
        if ok:
            log.info("窗口已关闭，desktop_app 退出 pid=%s", os.getpid())
            return 0

        # 4) 回退：默认浏览器打开；保持旧行为，进程继续作为页面服务宿主直到被结束
        log.warning("原生窗口不可用，回退默认浏览器打开 %s", url)
        try:
            webbrowser.open(url)
        except Exception:
            log.exception("webbrowser.open 失败")
        if thread is not None:
            log.info("回退模式：保持内嵌服务运行，直到本进程被结束")
            try:
                while thread.is_alive():
                    thread.join(timeout=1.0)
            except KeyboardInterrupt:
                pass
        log.info("desktop_app 退出 pid=%s（回退浏览器）", os.getpid())
        return 0
    finally:
        if server is not None and thread is not None:
            stopped = stop_server(server, thread, host, port)
            if not stopped:
                log.error("内嵌服务停止后线程或端口仍未释放")


if __name__ == "__main__":
    sys.exit(main())

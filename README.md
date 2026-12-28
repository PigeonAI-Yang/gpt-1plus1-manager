# GPT-1Plus1-Manager

本地 Web 控制台：管理 ChatGPT Pro「1+1 滚动养号」的两个隔离浏览器槽位（主力 / 接班备用），并提供 Codex 本地凭据 / 状态残留的白名单精准清理。

单服务同源：FastAPI + uvicorn 后端（仅监听 `127.0.0.1:18990`）＋ 单文件暗色仪表盘 `index.html`。

## 功能

- **双槽位（1+1）**：`slot_a` 主力 Pro 号（4 周周期，满 21 天提示「第 4 周：可安全出 API 赠金」）、`slot_b` 接班备用号（养号满 14 天提示「已养满：可随时接班」）。
- **代理防呆 + 强制代理**：启动隔离浏览器前先 TCP 探测本地代理（默认 `127.0.0.1:17890`），不通直接拦截；启动命令显式携带 `--proxy-server=http://<proxy_host>:<proxy_port>`，避免全新隔离 profile 回退直连泄露 IP。
- **一键隔离启动浏览器**：`--user-data-dir=<slot profile_dir> --proxy-server=<本地代理> --no-first-run --no-default-browser-check --force-webrtc-ip-handling-policy=disable_non_proxied_udp https://chatgpt.com`，每次打开自动记 `last_opened_at` / `open_count`；无 Chrome 时回退 Edge。
- **Codex 指纹精准清理**：严格白名单（14 项，见下），`dry_run=true` 先预览，`false` 才逐项删除并返回核验结果；绝不递归删 `.codex` 根。
- **主力号退役并扶正备用号**：先校验 `slot_a` 删除边界、`slot_b` 真实目录 / 养号日期与新备用目录可分配性，再检测 `slot_a` profile 是否被 Chrome 占用（占用则拒绝）→ 先执行 Codex 清理（失败则不销毁任何 profile）→ 删除 `slot_a` profile → `slot_b` 提升为 `slot_a`（`active_pro`、`pro_started_at`=今天）→ `slot_b` 重置为 `empty` 并分配新的干净目录。

## 运行

要求：Python 3.11+，`fastapi` 与 `uvicorn`。

```powershell
cd C:\CleanBrowser\GPT_Manager
python app.py          # → http://127.0.0.1:18990
```

Windows 桌面入口：`GPT账号控制台.bat`（端口未监听时用 `pythonw` 隐藏启动服务并等待就绪，然后打开默认浏览器；端口已在监听则只打开页面）。

自测：`python selftest.py`（221 项断言，全部在临时目录里跑，无真实副作用）。

## 桌面端

`desktop_app.py` 是单进程自包含的桌面入口（窗口即应用，无控制台窗口，用 `pythonw` 启动）：

```powershell
pythonw desktop_app.py
```

- **单实例**：启动时先抢 Windows 命名 Mutex `Local\GPT1Plus1Manager.DesktopApp`；已有桌面窗口时不再开第二扇窗，而是 `FindWindowW`（标题精确为 `GPT-1Plus1-Manager`）找到已有窗口，`ShowWindow(SW_RESTORE)` + `SetForegroundWindow` 拉到前台后退出 0；找不到窗口也直接退出 0。Mutex 只约束桌面窗口实例。
- **冷启动与接管 `127.0.0.1:18990`**：双击快捷方式就是冷启动；端口未监听时，本进程后台 daemon 线程起 `uvicorn.Server(Config(app, 127.0.0.1, 18990, log_level="warning"))`，等到 `server.started` 且端口可连再开窗。若端口上已有自家旧后台服务（例如先前由 `pythonw app.py` 启动），桌面端先 `POST /api/shutdown` 请它退出并等待端口释放，再由本进程接管；若旧服务停不掉则退出 3，不硬闯。端口被其它程序占用则写日志后退出 2。
- **窗口即应用**：主线程用 [pywebview](https://pywebview.flowrl.com/) 6.x 打开原生窗口（Edge WebView2），标题 `GPT-1Plus1-Manager`，初始 1280×860，最小 960×640，可缩放；`webview.start()` 阻塞到窗口关闭。关闭窗口时窗口与后台服务一起退出：桌面进程执行 `server.should_exit = True` + `thread.join()`，等内嵌服务退出、18990 端口释放后进程结束；再次打开快捷方式会重新冷启动。
- **回退**：pywebview 缺失或初始化失败时，用 `webbrowser.open` 打开页面并在 `logs/desktop.log` 写明原因（回退时进程保持存活继续提供页面，与旧 `.bat` 行为一致）。
- **日志**：`logs/desktop.log`（桌面入口事件）与 `logs/server.log`（`pythonw` 下被重定向的 stdout/stderr）。
- **依赖**：除 `fastapi` / `uvicorn` 外仅需 `pip install pywebview`（系统需有 WebView2 Runtime，Windows 11 自带）。
- **图标**：`app.ico`（16/32/48/64/128/256 多尺寸，深色圆角底 + 亮色 1+1，由 Pillow 绘制）。窗口创建后尽力用 WinForms `Icon` 设为窗口图标；任务栏/快捷方式图标同时由 `.lnk` 的 IconLocation 兜底。
- **快捷方式**（`.lnk`，可用 WScript.Shell 创建）：目标 `pythonw.exe` 完整路径，参数 `"<项目目录>\desktop_app.py"`，起始位置 `<项目目录>`，图标 `<项目目录>\app.ico`，描述 `GPT-1Plus1-Manager`。旧版 `GPT账号控制台.bat` 保留可用。

## 质量门禁

本地质量门禁四条命令：

```powershell
python -m ruff check .
python -m mypy app.py desktop_app.py selftest.py scripts/guard.py
python scripts/guard.py
python selftest.py
```

CI 有两个并行 job：`selftest`（行为自测）与 `static`（Ruff + mypy + 仓库结构守卫）。结构守卫包含脱敏检查和行数棘轮：`app.py` / `index.html` / `selftest.py` / `desktop_app.py` 的允许行数固定写在 `scripts/guard_limits.json`，超过即失败；要增加行数必须同时减少其他行，或显式修改 limits 让变化在 PR 中可见。未列入 limits 的 tracked `.py` 文件（`scripts/guard.py` 除外）不得超过 400 行。

## 状态文件 `state.json`

```json
{
  "proxy_host": "127.0.0.1",
  "proxy_port": 17890,
  "slots": {
    "slot_a": { "label": "当前 Pro 主力号", "profile_dir": "C:\\CleanBrowser\\OpenAI_Pro_New", "status": "active_pro", "created_at": "2026-12-28", "pro_started_at": "2026-12-28", "last_opened_at": null, "open_count": 0, "notes": "" },
    "slot_b": { "label": "下月接班备用号", "profile_dir": "C:\\CleanBrowser\\OpenAI_Pro_Next", "status": "empty", "created_at": null, "pro_started_at": null, "last_opened_at": null, "open_count": 0, "notes": "" }
  }
}
```

首次启动若 `state.json` 不存在会自动按上面的默认值初始化；写入为原子替换。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/status` | `state.json` 全部内容 + 实时探测（`proxy_alive`、`chrome_path`、`codex_residue_files`）+ 派生天数（`slot_a_week4_ready`、`slot_b_nurture_ready` 等） |
| POST | `/api/slot/{slot_id}/update` | body: `{label, status, created_at, pro_started_at, notes}`，只改传入字段；日期范围限制为 `2000-01-01..2100-12-31` |
| POST | `/api/slot/{slot_id}/launch` | 代理不通 → 409「代理 127.0.0.1:17890 未运行，已阻止启动以防直连泄露 IP」；通 → 以隔离 profile 启动 Chrome/Edge 并更新计数 |
| POST | `/api/codex/clean` | body: `{dry_run: true\|false}`；`dry_run=true` 仅返回将删除清单，`false` 逐项删除并返回核验结果 |
| POST | `/api/slot/retire-and-promote` | body: `{confirm: true}`；退役 `slot_a`、清理 Codex、扶正 `slot_b` |
| POST | `/api/shutdown` | 仅对经 `app.py` 入口直接启动的服务有效：返回 200 后延迟 0.2s 触发 uvicorn 优雅退出并释放端口；TestClient/桌面内嵌服务返回 503 |

本地接口防护：所有请求的 `Host` 必须是 `127.0.0.1` / `localhost` / `::1`；所有非 `GET/HEAD/OPTIONS` 请求必须携带 `X-GPT-Manager-Request: 1`（前端已自动携带）。这可阻止 HTML 表单 / 跨站 fetch 的 CSRF 调用，以及 DNS rebinding 风格 Host 访问。

## Codex 清理白名单（写死在 `app.py`）

根：`%CODEX_HOME%`（未设置时回退 `%USERPROFILE%\.codex`）与 `%APPDATA%\Codex\web`；仅以下 14 项，存在才删：

```
.credentials.json
.cockpit_codex_auth.json
.cockpit_codex_auth.json.bak
auth.json.bak
auth.json.lock
auth.lock
cap_sid
installation_id
.codex-global-state.json
.codex-global-state.json.bak
.codex-global-state.json.bak.bak
secrets\               (目录)
.sandbox-secrets\      (目录)
%APPDATA%\Codex\web\   (目录)
```

**绝不触碰**：`config.toml`、`.env`、`worktrees`、`skills`、`agents`、`projects`、`memories`、`sessions`、`*.sqlite` 及主 Chrome 配置；不对 `.codex` 根递归删除。删除前会做路径规范化校验，路径必须严格等于白名单解析结果。

> 白名单位置在 `app.py` 的 `CODEX_*` 常量里；根目录读 `CODEX_HOME`（未设置时 `~/.codex`）与 `%APPDATA%`，不写死用户名。要增减白名单条目改 `CODEX_FILE_NAMES` / `CODEX_DIR_NAMES`；slot 默认目录在 `CLEAN_BROWSER_DIR` / `DEFAULT_SLOT_*`（默认 `C:\CleanBrowser\...`）。

## CI

`.github/workflows/ci.yml` 在 `pull_request`、`push`（`main`）、`workflow_dispatch` 时运行：

- Runner：`windows-latest`；Python 3.11（`actions/setup-python@v5`）
- 依赖：`fastapi uvicorn httpx`（`selftest.py` 使用 `fastapi.testclient`，桌面端 `desktop_app.py` 的 pywebview 为懒加载，CI 无需安装）
- 步骤：`python selftest.py`（任何断言 FAIL 时脚本以 exit code 1 退出，job 失败）
- Job 名 / 必需检查名：`selftest`

`main` 分支保护：必需状态检查 `selftest`（strict：分支需先更新到 `main` 最新才能合入）、管理员同样受约束（enforce_admins）、禁止强推、要求线性历史（仅允许 squash / rebase 合入）。

## 说明

- 所有服务只绑 `127.0.0.1`，不对外暴露；API 另做 Host 白名单与自定义头 CSRF 防护。
- `retire-and-promote` 删除 profile 采用白名单边界：只允许删除 `CLEAN_BROWSER_DIR` 的直接子目录，并显式拒绝应用项目目录、链接 / 联接点和与其它槽位重叠的路径。
- `slot_b` 目录不存在、不是目录、是链接 / 联接点或 `created_at` 非法时，退役操作会在任何不可逆删除前拒绝扶正。
- 前端自带二次确认：执行清理 / 退役前先弹出将被删除的路径清单。

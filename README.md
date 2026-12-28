# GPT-1Plus1-Manager

本地 Web 控制台：管理 ChatGPT Pro「1+1 滚动养号」的两个隔离浏览器槽位（主力 / 接班备用），并提供 Codex 本地凭据 / 状态残留的白名单精准清理。

单服务同源：FastAPI + uvicorn 后端（仅监听 `127.0.0.1:18990`）＋ 单文件暗色仪表盘 `index.html`。

## 功能

- **双槽位（1+1）**：`slot_a` 主力 Pro 号（4 周周期，满 21 天提示「第 4 周：可安全出 API 赠金」）、`slot_b` 接班备用号（养号满 14 天提示「已养满：可随时接班」）。
- **代理防呆**：启动隔离 Chrome 前先 TCP 探测本地代理（默认 `127.0.0.1:17890`），不通直接拦截并报错，防止直连泄露 IP。
- **一键隔离启动 Chrome**：`--user-data-dir=<slot profile_dir> --no-first-run --no-default-browser-check --force-webrtc-ip-handling-policy=disable_non_proxied_udp https://chatgpt.com`，每次打开自动记 `last_opened_at` / `open_count`。
- **Codex 指纹精准清理**：严格白名单（14 项，见下），`dry_run=true` 先预览，`false` 才逐项删除并返回核验结果；绝不递归删 `.codex` 根。
- **主力号退役并扶正备用号**：检测 `slot_a` profile 是否被 Chrome 占用（占用则拒绝）→ 删除该 profile → 自动执行一次 Codex 清理 → `slot_b` 提升为 `slot_a`（`active_pro`、`pro_started_at`=今天）→ `slot_b` 重置为 `empty` 并分配新的干净目录。

## 运行

要求：Python 3.11+，`fastapi` 与 `uvicorn`。

```powershell
cd C:\CleanBrowser\GPT_Manager
python app.py          # → http://127.0.0.1:18990
```

Windows 桌面入口：`GPT账号控制台.bat`（端口未监听时用 `pythonw` 隐藏启动服务并等待就绪，然后打开默认浏览器；端口已在监听则只打开页面）。

自测：`python selftest.py`（171 项断言，全部在临时目录里跑，无真实副作用）。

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
| POST | `/api/slot/{slot_id}/update` | body: `{label, status, created_at, pro_started_at, notes}`，只改传入字段 |
| POST | `/api/slot/{slot_id}/launch` | 代理不通 → 409「代理 127.0.0.1:17890 未运行，已阻止启动以防直连泄露 IP」；通 → 以隔离 profile 启动 Chrome/Edge 并更新计数 |
| POST | `/api/codex/clean` | body: `{dry_run: true\|false}`；`dry_run=true` 仅返回将删除清单，`false` 逐项删除并返回核验结果 |
| POST | `/api/slot/retire-and-promote` | body: `{confirm: true}`；退役 `slot_a`、清理 Codex、扶正 `slot_b` |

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

## 说明

- 所有服务只绑 `127.0.0.1`，不对外暴露。
- 前端自带二次确认：执行清理 / 退役前先弹出将被删除的路径清单。

#!/usr/bin/env python
"""GPT-1Plus1-Manager 最小自测。

全部在临时目录中运行：不读写真实 state.json、不触碰真实 Chrome profile、
不触碰真实 .codex / %APPDATA%\\Codex、不拉起真实浏览器窗口、不访问真实 17890 代理。
运行：python selftest.py
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

import app as A  # noqa: E402

_PASS = 0
_FAIL = 0
_FAILED_NAMES: list[str] = []


def check(name: str, cond: object, detail: str = "") -> bool:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  [PASS] {name}")
        return True
    _FAIL += 1
    _FAILED_NAMES.append(name)
    print(f"  [FAIL] {name}" + (f"  -- {detail}" if detail else ""))
    return False


def expect_eq(name: str, got: object, want: object) -> bool:
    return check(name, got == want, f"got={got!r}, want={want!r}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


@contextlib.contextmanager
def patched(**kw: Any) -> Iterator[None]:
    old = {k: getattr(A, k) for k in kw}
    try:
        for k, v in kw.items():
            setattr(A, k, v)
        yield
    finally:
        for k, v in old.items():
            setattr(A, k, v)


def make_client() -> TestClient:
    return TestClient(
        A.app,
        base_url="http://127.0.0.1",
        headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE},
    )


def frontend_source() -> str:
    html = (HERE / "index.html").read_text(encoding="utf-8")
    js = (HERE / "static" / "app.js").read_text(encoding="utf-8")
    return html + "\n" + js


def _env_fingerprint(paths: Iterable[str | Path]) -> dict[str, dict[str, Any]]:
    """记录路径存在性与浅层指纹；目录只看顶层条目，不递归深扫。"""
    result: dict[str, dict[str, Any]] = {}
    for raw_path in paths:
        path = Path(raw_path)
        key = str(path)
        try:
            if not os.path.lexists(path):
                result[key] = {"type": "absent"}
                continue
            st = path.stat()
            if path.is_file():
                result[key] = {"type": "file", "size": st.st_size, "mtime_ns": st.st_mtime_ns}
                continue
            if path.is_dir():
                entries: list[dict[str, Any]] = []
                with os.scandir(path) as scan:
                    for entry in scan:
                        try:
                            entry_st = entry.stat(follow_symlinks=False)
                            entries.append(
                                {
                                    "name": entry.name,
                                    "size": entry_st.st_size,
                                    "mtime_ns": entry_st.st_mtime_ns,
                                    "is_dir": entry.is_dir(follow_symlinks=False),
                                }
                            )
                        except OSError as exc:
                            entries.append({"name": entry.name, "error": type(exc).__name__})
                entries.sort(key=lambda item: str(item["name"]))
                result[key] = {"type": "dir", "entries": entries}
                continue
            result[key] = {"type": "other", "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        except OSError as exc:
            result[key] = {"type": "error", "error": type(exc).__name__}
    return result


def _real_isolation_paths() -> list[Path]:
    appdata = os.environ.get("APPDATA")
    roaming = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return [
        Path(r"C:\CleanBrowser\OpenAI_Pro_New"),
        Path(r"C:\CleanBrowser\OpenAI_Pro_Next"),
        HERE / "state.json",
        Path.home() / ".codex",
        roaming / "Codex",
    ]


# ---------------------------------------------------------------------
# 1. state.json 默认初始化 / 原子读写
# ---------------------------------------------------------------------
def t_state(tmp: Path) -> None:
    section("1. state.json 默认初始化 / 原子读写")
    state_dir = tmp / "state1"
    sf = state_dir / "state.json"
    with patched(STATE_FILE=sf):
        st = A.load_state()
        check("state.json 不存在时自动创建", sf.is_file())
        check("proxy 默认 127.0.0.1:17890", st["proxy_host"] == "127.0.0.1" and st["proxy_port"] == 17890)
        a, b = st["slots"]["slot_a"], st["slots"]["slot_b"]
        check(
            "slot_a 绑定 C:\\CleanBrowser\\OpenAI_Pro_New 且 active_pro",
            a["profile_dir"] == r"C:\CleanBrowser\OpenAI_Pro_New" and a["status"] == "active_pro" and a["label"] == "当前 Pro 主力号",
        )
        check(
            "slot_a 默认日期 2026-12-28 / last_opened_at=null / open_count=0",
            a["created_at"] == "2026-12-28" and a["pro_started_at"] == "2026-12-28" and a["last_opened_at"] is None and a["open_count"] == 0,
        )
        check(
            "slot_b 默认空槽位 + OpenAI_Pro_Next",
            b["profile_dir"] == r"C:\CleanBrowser\OpenAI_Pro_Next" and b["status"] == "empty" and b["created_at"] is None
            and b["pro_started_at"] is None and b["label"] == "下月接班备用号" and b["open_count"] == 0,
        )
        expect_eq("固定只有 slot_a / slot_b 两个槽位", sorted(st["slots"].keys()), ["slot_a", "slot_b"])

        st["slots"]["slot_b"]["notes"] = "原子写入测试"
        A.save_state(st)
        st2 = A.load_state()
        expect_eq("保存后可重新读回", st2["slots"]["slot_b"]["notes"], "原子写入测试")
        leftovers = [p.name for p in state_dir.iterdir() if p.name != "state.json"]
        expect_eq("原子替换后无临时文件残留", leftovers, [])
        raw = json.loads(sf.read_text(encoding="utf-8"))
        expect_eq("落盘 JSON 中 slot_a.profile_dir 正确", raw["slots"]["slot_a"]["profile_dir"], r"C:\CleanBrowser\OpenAI_Pro_New")
        A.save_state(st2)
        expect_eq("重复保存仍无残留", [p.name for p in state_dir.iterdir()], ["state.json"])


# ---------------------------------------------------------------------
# 2. 天数计算
# ---------------------------------------------------------------------
def t_days() -> None:
    section("2. 派生天数计算（固定 today=2026-12-29）")
    today = date(2026, 12, 29)

    def slot_a(pro: str | None, created: str | None = None) -> dict[str, Any]:
        s = A.default_state()["slots"]["slot_a"]
        s["pro_started_at"] = pro
        s["created_at"] = created
        return s

    def slot_b(created: str | None) -> dict[str, Any]:
        s = A.default_state()["slots"]["slot_b"]
        s["created_at"] = created
        return s

    e = A._enrich_slot("slot_a", slot_a("2026-12-08"), today)
    expect_eq("slot_a 2026-12-08 → elapsed_days=21", e["elapsed_days"], 21)
    expect_eq("slot_a 满 21 天 → week4_cashout_ready=True", e["week4_cashout_ready"], True)
    expect_eq("slot_a 满 21 天 → days_left_to_4weeks=7", e["days_left_to_4weeks"], 7)
    expect_eq("slot_a 满 21 天 → badge 文案", e["cashout_badge"], "第 4 周：可安全出 API 赠金")
    expect_eq("slot_a 满 21 天 → 进度 75%", e["progress_pct_4weeks"], 75.0)
    expect_eq("slot_a 第 4 周起始日=2026-12-29", e["week4_ready_date"], "2026-12-29")
    expect_eq("slot_a 4 周周期结束日=2027-01-05", e["cycle_end_date"], "2027-01-05")

    e = A._enrich_slot("slot_a", slot_a("2026-12-09"), today)
    expect_eq(
        "slot_a 20 天未满 21 → ready=False 且无 badge",
        (e["elapsed_days"], e["week4_cashout_ready"], e["cashout_badge"], e["days_left_to_4weeks"]),
        (20, False, None, 8),
    )
    e = A._enrich_slot("slot_a", slot_a("2026-12-29"), today)
    expect_eq("slot_a 当天起算 → 0 天 / 剩 28 天", (e["elapsed_days"], e["days_left_to_4weeks"], e["week4_cashout_ready"]), (0, 28, False))
    e = A._enrich_slot("slot_a", slot_a("2026-12-01"), today)
    expect_eq(
        "slot_a 满 28 天 → 剩 0 天 / 进度 100 / ready",
        (e["elapsed_days"], e["days_left_to_4weeks"], e["progress_pct_4weeks"], e["week4_cashout_ready"]),
        (28, 0, 100.0, True),
    )
    e = A._enrich_slot("slot_a", slot_a("2026-11-01"), today)
    expect_eq(
        "slot_a 超过 28 天 → 进度封顶 100 且仍 ready",
        (e["elapsed_days"], e["days_left_to_4weeks"], e["progress_pct_4weeks"], e["week4_cashout_ready"]),
        (58, 0, 100.0, True),
    )
    e = A._enrich_slot("slot_a", slot_a(None, "2026-12-22"), today)
    expect_eq("slot_a pro_started_at 为空时回退 created_at", (e["elapsed_days"], e["days_left_to_4weeks"]), (7, 21))
    e = A._enrich_slot("slot_a", slot_a(None, None), today)
    expect_eq(
        "slot_a 无日期 → 派生值为空 / ready=False",
        (e["elapsed_days"], e["days_left_to_4weeks"], e["week4_cashout_ready"], e["progress_pct_4weeks"], e["cashout_badge"]),
        (None, None, False, 0.0, None),
    )
    e = A._enrich_slot("slot_a", slot_a("2027-01-10"), today)
    expect_eq("slot_a 未来日期 → 夹到 0 天", e["elapsed_days"], 0)

    e = A._enrich_slot("slot_b", slot_b("2026-12-15"), today)
    expect_eq(
        "slot_b 满 14 天 → nurture_days=14 / ready / left=0 / badge",
        (e["nurture_days"], e["nurture_ready"], e["days_left_to_nurture"], e["nurture_badge"], e["progress_pct_nurture"]),
        (14, True, 0, "已养满：可随时接班", 100.0),
    )
    e = A._enrich_slot("slot_b", slot_b("2026-12-16"), today)
    expect_eq(
        "slot_b 13 天 → 未满，差 1 天，无 badge",
        (e["nurture_days"], e["nurture_ready"], e["days_left_to_nurture"], e["nurture_badge"]),
        (13, False, 1, None),
    )
    e = A._enrich_slot("slot_b", slot_b("2026-12-29"), today)
    expect_eq("slot_b 当天创建 → 0 天", (e["nurture_days"], e["nurture_ready"], e["days_left_to_nurture"], e["progress_pct_nurture"]), (0, False, 14, 0.0))
    e = A._enrich_slot("slot_b", slot_b(None), today)
    expect_eq(
        "slot_b 无日期 → 空值 / False",
        (e["nurture_days"], e["nurture_ready"], e["days_left_to_nurture"], e["progress_pct_nurture"], e["nurture_badge"]),
        (None, False, None, 0.0, None),
    )

    e = A._enrich_slot("slot_a", slot_a("2026-12-28"), date.today())
    expect_eq("默认 state（pro_started_at=2026-12-28）按真实今天计算", e["elapsed_days"], max(0, (date.today() - date(2026, 12, 28)).days))


# ---------------------------------------------------------------------
# 2b. core/ 纯逻辑抽离等价性
# ---------------------------------------------------------------------
def t_core_extract(tmp: Path) -> None:
    section("2b. core/ 纯逻辑抽离等价性")
    import core.allowlist as core_allowlist
    import core.dates as core_dates
    import core.paths as core_paths

    today = date(2026, 12, 29)
    check(
        "core.dates 三个周期常量与 app 模块级旧名字一致",
        (core_dates.SLOT_A_CYCLE_DAYS, core_dates.SLOT_A_CASHOUT_DAY, core_dates.SLOT_B_NURTURE_DAYS)
        == (A.SLOT_A_CYCLE_DAYS, A.SLOT_A_CASHOUT_DAY, A.SLOT_B_NURTURE_DAYS),
    )
    check(
        "core.dates.parse_iso_date 有效/非法样例与 A.parse_iso_date 一致",
        core_dates.parse_iso_date("2026-12-29") == A.parse_iso_date("2026-12-29") == date(2026, 12, 29)
        and core_dates.parse_iso_date("2026-02-30") is A.parse_iso_date("2026-02-30") is None,
    )
    expect_eq("core.dates.safe_add_days 正常日期加法", core_dates.safe_add_days(date(2026, 12, 29), 21), "2027-01-19")
    check("core.dates.safe_add_days 日期加法溢出返回 None", core_dates.safe_add_days(date(9999, 12, 31), 1) is None)

    missing_profile = str(tmp / "core_missing_profile")
    sample_a = {
        "profile_dir": missing_profile,
        "status": "active_pro",
        "created_at": "2026-12-08",
        "pro_started_at": "2026-12-08",
    }
    sample_b = {
        "profile_dir": missing_profile,
        "status": "nurturing",
        "created_at": "2026-12-15",
        "pro_started_at": None,
    }
    check("core.dates.enrich_slot 与 A._enrich_slot 的 slot_a 样例输出一致", core_dates.enrich_slot("slot_a", sample_a, today) == A._enrich_slot("slot_a", sample_a, today))
    check("core.dates.enrich_slot 与 A._enrich_slot 的 slot_b 样例输出一致", core_dates.enrich_slot("slot_b", sample_b, today) == A._enrich_slot("slot_b", sample_b, today))
    injected = core_dates.enrich_slot("slot_a", sample_a, today, path_exists=lambda _path: True)
    check("core.dates.enrich_slot 文件存在性完全由调用方注入", injected["profile_exists"] is True and core_dates.enrich_slot("slot_a", sample_a, today)["profile_exists"] is False)

    base_path = r"C:\CleanBrowser\OpenAI_Pro_New"
    verbatim = (chr(92) * 2 + "?" + chr(92)) + base_path
    check(
        "core.paths.canonicalize_path_for_identity 尾点/verbatim 样例与 app 一致",
        core_paths.canonicalize_path_for_identity(base_path + ".") == A.canonicalize_path_for_identity(base_path + ".")
        and core_paths.canonicalize_path_for_identity(verbatim) == A.canonicalize_path_for_identity(verbatim),
    )
    check(
        "core.paths.canonicalize_path_for_identity 尾空格/混合斜杠样例与 app 一致",
        core_paths.canonicalize_path_for_identity(base_path + " ") == A.canonicalize_path_for_identity(base_path + " ")
        and core_paths.canonicalize_path_for_identity(base_path.replace(chr(92), "/")) == A.canonicalize_path_for_identity(base_path.replace(chr(92), "/")),
    )

    procs = [
        (101, r'chrome.exe --user-data-dir="C:\CleanBrowser\OpenAI_Pro_New" https://chatgpt.com'),
        (102, r'chrome.exe --user-data-dir="C:\CleanBrowser\OpenAI_Pro_New2"'),
        (103, "msedge.exe --user-data-dir=C:/CleanBrowser/OpenAI_Pro_New/Default"),
    ]
    check(
        "core.paths.find_process_hits 与 A.find_processes_using_path 结果一致",
        core_paths.find_process_hits(base_path, procs) == A.find_processes_using_path(base_path, provider=lambda: procs),
    )
    check("core.allowlist.CODEX_FILE_NAMES 与 A.CODEX_FILE_NAMES 相等", core_allowlist.CODEX_FILE_NAMES == A.CODEX_FILE_NAMES)
    check(
        "core.allowlist 目录/web/保护名单与 app 模块级旧名字相等",
        (core_allowlist.CODEX_DIR_NAMES, core_allowlist.CODEX_WEB_NAME, core_allowlist.CODEX_PROTECTED_NAMES)
        == (A.CODEX_DIR_NAMES, A.CODEX_WEB_NAME, A.CODEX_PROTECTED_NAMES),
    )


# ---------------------------------------------------------------------
# 3. 白名单与路径规范化校验
# ---------------------------------------------------------------------
def t_whitelist(tmp: Path) -> None:
    section("3. Codex 白名单与路径规范化校验")
    root = tmp / "wl" / "codex_home"
    appdir = tmp / "wl" / "Roaming_Codex"
    targets = A.build_clean_targets(str(root), str(appdir))
    expect_eq("白名单固定 14 项", len(targets), 14)
    expect_eq("文件项 11 个", len(A.CODEX_FILE_NAMES), 11)
    expect_eq("目录项 2 个 + web 目录 1 个", len(A.CODEX_DIR_NAMES), 2)
    expected_names = [
        ".credentials.json", ".cockpit_codex_auth.json", ".cockpit_codex_auth.json.bak",
        "auth.json.bak", "auth.json.lock", "auth.lock", "cap_sid", "installation_id",
        ".codex-global-state.json", ".codex-global-state.json.bak", ".codex-global-state.json.bak.bak",
        "secrets", ".sandbox-secrets", "web",
    ]
    expect_eq("白名单条目与规格逐项一致", [t["name"] for t in targets], expected_names)
    expect_eq("web 目标 = <APPDATA>\\Codex\\web", os.path.normcase(targets[-1]["path"]), os.path.normcase(os.path.join(str(appdir), "web")))
    check("前 13 项均为 .codex 根的直接子项", all(os.path.dirname(t["path"]) == str(root) for t in targets[:13]))
    check(
        "没有任何目标等于 .codex 根或 APPDATA\\Codex 根",
        all(os.path.normcase(t["path"]) not in (os.path.normcase(str(root)), os.path.normcase(str(appdir))) for t in targets),
    )
    check("保护名单不出现在白名单中", not (set(t["name"] for t in targets) & set(A.CODEX_PROTECTED_NAMES)))

    bad_names = ["../evil", "..\\evil", "a/b", "a\\b", "", ".", "..", "C:\\evil", "installation_id/..", "secrets/../config.toml"]
    for bad in bad_names:
        raised = False
        try:
            A._safe_child(str(root), bad)
        except ValueError:
            raised = True
        check(f"_safe_child 拒绝非法条目 {bad!r}", raised)

    good = A._safe_child(str(root), "installation_id")
    expect_eq("_safe_child 合法条目规范化正确", os.path.normcase(good), os.path.normcase(os.path.join(str(root), "installation_id")))


# ---------------------------------------------------------------------
# 4. Codex 精准清理（临时目录）
# ---------------------------------------------------------------------
PROTECTED_DIR_FILES = [("worktrees", "w.txt"), ("skills", "skill.md"), ("agents", "agent.md"), ("projects", "p.txt"), ("memories", "m.txt"), ("sessions", "sess.jsonl")]


def build_fake_codex(base: Path) -> tuple[Path, Path, dict[str, str]]:
    root = base / "fake_codex_home"
    appdir = base / "fake_Roaming_Codex"
    root.mkdir(parents=True)
    appdir.mkdir(parents=True)
    for name in A.CODEX_FILE_NAMES:
        text = "0123456789abcdefghijklmnopqrstuvwxyz" if name == "installation_id" else "content-" + name
        (root / name).write_text(text, encoding="utf-8")
    for name in A.CODEX_DIR_NAMES:
        (root / name).mkdir()
        (root / name / "inner.txt").write_text("inner", encoding="utf-8")
    (root / "secrets" / "ro.txt").write_text("readonly", encoding="utf-8")
    os.chmod(root / "secrets" / "ro.txt", stat.S_IREAD)
    (appdir / "web").mkdir()
    (appdir / "web" / "cache.bin").write_text("cache", encoding="utf-8")

    protected = {
        "config.toml": "model = 'gpt-5'\n",
        ".env": "SECRET=keep\n",
        "auth.json": "{\"not\": \"whitelisted\"}",
        ".codex-global-state.json.tmp-123": "tmp-decoy",
        "..codex-global-state.json.bak.tmp-456": "tmp-decoy2",
        "config.toml.bak": "backup-keep",
        "memories_1.sqlite": "sqlite-keep",
        "state.sqlite": "sqlite-keep2",
    }
    for name, text in protected.items():
        (root / name).write_text(text, encoding="utf-8")
    for d, f in PROTECTED_DIR_FILES:
        (root / d).mkdir()
        (root / d / f).write_text("keep-" + d, encoding="utf-8")
    (root / "sessions" / "installation_id").write_text("nested-decoy", encoding="utf-8")
    (appdir / "other.json").write_text("{\"other\": true}", encoding="utf-8")
    return root, appdir, protected


def _assert_protected_intact(root: Path, appdir: Path, protected: dict[str, str], tag: str) -> None:
    ok = all((root / name).exists() and (root / name).read_text(encoding="utf-8") == text for name, text in protected.items())
    check(f"{tag}：保护文件（config.toml/.env/*.sqlite/近似名干扰项等）内容完好", ok)
    ok_dirs = all((root / d / f).exists() for d, f in PROTECTED_DIR_FILES)
    check(f"{tag}：保护目录（worktrees/skills/agents/projects/memories/sessions）完好", ok_dirs)
    check(
        f"{tag}：sessions 内同名嵌套文件 installation_id 未被触碰",
        (root / "sessions" / "installation_id").read_text(encoding="utf-8") == "nested-decoy",
    )
    check(f"{tag}：%APPDATA%\\Codex 下非 web 文件未被触碰", (appdir / "other.json").exists())


def t_codex_clean(tmp: Path) -> None:
    section("4. Codex 白名单清理逻辑（临时目录：preview / delete / 二次执行 / junction）")
    root, appdir, protected = build_fake_codex(tmp / "clean1")

    dry = A.clean_codex(dry_run=True, codex_root=str(root), codex_app_dir=str(appdir))
    names = [i["name"] for i in dry["items"]]
    expect_eq("dry_run：列出全部 14 项存在的白名单条目", dry["count"], 14)
    expect_eq("dry_run：条目名与白名单一致", sorted(names), sorted(list(A.CODEX_FILE_NAMES) + list(A.CODEX_DIR_NAMES) + ["web"]))
    by_name = {i["name"]: i for i in dry["items"]}
    check("dry_run：installation_id 为文件且 size=36", by_name["installation_id"]["is_dir"] is False and by_name["installation_id"]["type"] == "file" and by_name["installation_id"]["size"] == 36)
    check("dry_run：secrets 为目录且 size=None", by_name["secrets"]["is_dir"] is True and by_name["secrets"]["type"] == "dir" and by_name["secrets"]["size"] is None)
    check("dry_run：web 为目录", by_name["web"]["is_dir"] is True and os.path.normcase(by_name["web"]["path"]) == os.path.normcase(str(appdir / "web")))
    check("dry_run：保护文件/近似名干扰项不出现在清单", not (set(names) & (set(A.CODEX_PROTECTED_NAMES) | {"auth.json", ".codex-global-state.json.tmp-123", "..codex-global-state.json.bak.tmp-456", "config.toml.bak", "memories_1.sqlite", "state.sqlite"})))
    check("dry_run：未删除任何文件", (root / "installation_id").exists() and (root / "secrets").is_dir() and (appdir / "web").is_dir())

    res = A.clean_codex(dry_run=False, codex_root=str(root), codex_app_dir=str(appdir))
    check("真实删除：ok=True / deleted=14 / absent=0 / failed=0", res["ok"] is True and res["deleted"] == 14 and res["absent"] == 0 and res["failed"] == 0, str({k: res.get(k) for k in ("ok", "deleted", "absent", "failed")}))
    statuses = {r["name"]: r["status"] for r in res["results"]}
    check("真实删除：14 项逐项核验均为 deleted", len(statuses) == 14 and all(v == "deleted" for v in statuses.values()), str(statuses))
    gone = all(not os.path.lexists(str(root / n)) for n in list(A.CODEX_FILE_NAMES) + list(A.CODEX_DIR_NAMES)) and not os.path.lexists(str(appdir / "web"))
    check("真实删除：白名单 14 项全部消失（含只读文件 secrets/ro.txt）", gone)
    check("真实删除：.codex 根与 %APPDATA%\\Codex 目录本身保留", root.is_dir() and appdir.is_dir())
    _assert_protected_intact(root, appdir, protected, "真实删除后")

    res2 = A.clean_codex(dry_run=False, codex_root=str(root), codex_app_dir=str(appdir))
    check("第二次执行：ok=True / deleted=0 / absent=14 / failed=0", res2["ok"] is True and res2["deleted"] == 0 and res2["absent"] == 14 and res2["failed"] == 0)
    check("第二次执行：逐项状态均为 absent", all(r["status"] == "absent" for r in res2["results"]))

    # 只重建 2 项，dry_run 只列存在的
    (root / "installation_id").write_text("reborn", encoding="utf-8")
    (root / "secrets").mkdir()
    dry2 = A.clean_codex(dry_run=True, codex_root=str(root), codex_app_dir=str(appdir))
    expect_eq("只列当前存在的白名单项（installation_id + secrets）", sorted(i["name"] for i in dry2["items"]), ["installation_id", "secrets"])

    # junction 安全：secrets 是指向外部目录的联接点时，只删联接点本身，不删目标内容
    victim = tmp / "clean1" / "victim_dir"
    victim.mkdir()
    (victim / "victim.txt").write_text("must-survive", encoding="utf-8")
    try:
        import _winapi  # type: ignore

        (root / "secrets").rmdir()  # 清掉上面 dry-run 测试重建的空目录，改为联接点
        _winapi.CreateJunction(str(victim), str(root / "secrets"))
        is_junc = A._entry_kind(str(root / "secrets")) == "junction"
        check("junction 被识别为 junction 类型", is_junc)
        res3 = A.clean_codex(dry_run=False, codex_root=str(root), codex_app_dir=str(appdir))
        by_name3 = {r["name"]: r for r in res3["results"]}
        check("junction(secrets) 被删除且核验 deleted", by_name3["secrets"]["status"] == "deleted" and not os.path.lexists(str(root / "secrets")))
        check("junction 指向的外部目录内容完好（未被跟随删除）", (victim / "victim.txt").read_text(encoding="utf-8") == "must-survive")
        check("同轮重生的 installation_id 也被删除", not (root / "installation_id").exists() and res3["deleted"] == 2 and res3["failed"] == 0)
    except ImportError:
        print("  [SKIP] 非 Windows，跳过 junction 测试")


# ---------------------------------------------------------------------
# 5. 进程占用匹配边界
# ---------------------------------------------------------------------
def t_process_match() -> None:
    section("5. Chrome 进程占用匹配边界")
    procs = [
        (101, '"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --user-data-dir="C:\\CleanBrowser\\OpenAI_Pro_New" https://chatgpt.com'),
        (102, '"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --type=renderer --user-data-dir="C:\\CleanBrowser\\OpenAI_Pro_New2"'),
        (103, "msedge.exe --user-data-dir=C:/CleanBrowser/OpenAI_Pro_New/Default"),
        (104, "chrome.exe --user-data-dir=C:\\CleanBrowser\\Other"),
        (105, ""),
    ]
    hits = A.find_processes_using_path(r"C:\CleanBrowser\OpenAI_Pro_New", provider=lambda: procs)
    expect_eq("只命中真正使用该目录的 PID（不误配 OpenAI_Pro_New2 / Other）", sorted(h["pid"] for h in hits), [101, 103])
    expect_eq("空路径不命中", A.find_processes_using_path("", provider=lambda: procs), [])
    hits2 = A.find_processes_using_path(r"C:\CleanBrowser\OpenAI_Pro_New", provider=lambda: [(9, "chrome.exe --user-data-dir=C:\\CleanBrowser\\OpenAI_Pro_New\\")])
    expect_eq("目录尾部带反斜杠也算占用", [h["pid"] for h in hits2], [9])


# ---------------------------------------------------------------------
# 6. update API
# ---------------------------------------------------------------------
def t_update_api(tmp: Path) -> None:
    section("6. POST /api/slot/{slot_id}/update（TestClient + 临时 state）")
    base = tmp / "api_update"
    base.mkdir(parents=True)
    sf = base / "state.json"
    probe_calls: list[tuple[str, int]] = []

    def fake_probe(h: str, p: int, timeout: float = 1.0) -> bool:
        probe_calls.append((h, p))
        return True

    with patched(STATE_FILE=sf, CODEX_ROOT=tmp / "no_codex", CODEX_ROAMING_DIR=tmp / "no_appdata", probe_tcp=fake_probe):
        with make_client() as client:
            r = client.get("/api/status")
            j = r.json()
            expect_eq("GET /api/status → 200", r.status_code, 200)
            check("status 含实时探测字段 proxy_alive / chrome_path / codex_residue_files", j["proxy_alive"] is True and isinstance(j["chrome_path"], str) and j["codex_residue_files"] == [])
            expect_eq("status 探测使用 proxy_host:proxy_port (127.0.0.1:17890)", probe_calls[-1], ("127.0.0.1", 17890))
            expect_eq("status 中 slot_a.elapsed_days 按今天-2026-12-28 计算", j["slots"]["slot_a"]["elapsed_days"], max(0, (date.today() - date(2026, 12, 28)).days))
            check("status 中 slot_b 空槽派生值为 None/False", j["slots"]["slot_b"]["nurture_days"] is None and j["slots"]["slot_b"]["nurture_ready"] is False)

            r = client.post("/api/slot/slot_b/update", json={"label": "十一月备用号", "status": "nurturing", "created_at": "2026-12-20", "pro_started_at": None, "notes": "已注册，等待养号"})
            j2 = r.json()
            expect_eq("slot_b update → 200", r.status_code, 200)
            check("update 返回 ok + updated_fields", j2.get("ok") is True and set(j2.get("updated_fields", [])) == {"label", "status", "created_at", "pro_started_at", "notes"})
            check("slot_b 字段已按 body 更新", j2["slot"]["label"] == "十一月备用号" and j2["slot"]["status"] == "nurturing" and j2["slot"]["created_at"] == "2026-12-20" and j2["slot"]["notes"] == "已注册，等待养号")
            expect_eq("update 返回带派生字段 nurture_days", j2["slot"]["nurture_days"], max(0, (date.today() - date(2026, 12, 20)).days))

            r = client.post("/api/slot/slot_b/update", json={"notes": "只改备注"})
            j3 = r.json()
            check("只传 notes 时其它字段保持不变", r.status_code == 200 and j3["slot"]["notes"] == "只改备注" and j3["slot"]["label"] == "十一月备用号" and j3["slot"]["created_at"] == "2026-12-20")
            disk = json.loads(sf.read_text(encoding="utf-8"))
            check("update 已原子落盘到 state.json", disk["slots"]["slot_b"]["label"] == "十一月备用号" and disk["slots"]["slot_a"]["profile_dir"] == r"C:\CleanBrowser\OpenAI_Pro_New")
            check("slot_a 未被误改", disk["slots"]["slot_a"]["open_count"] == 0 and disk["slots"]["slot_a"]["label"] == "当前 Pro 主力号")

            cases = [
                ("/api/slot/slot_c/update", {"label": "x"}, 404, "未知 slot_id → 404"),
                ("/api/slot/slot_b/update", {"status": "weird"}, 400, "非法 status → 400"),
                ("/api/slot/slot_b/update", {"created_at": "2026/12/20"}, 400, "非法日期格式 → 400"),
                ("/api/slot/slot_b/update", {"created_at": "2026-02-30"}, 400, "不存在的日期 → 400"),
                ("/api/slot/slot_a/update", {"profile_dir": "C:\\Windows"}, 400, "试图修改 profile_dir → 400"),
                ("/api/slot/slot_a/update", {"label": "   "}, 400, "空白 label → 400"),
                ("/api/slot/slot_a/update", {"notes": 123}, 400, "非字符串 notes → 400"),
            ]
            for url, body, code, name in cases:
                rr = client.post(url, json=body)
                check(name, rr.status_code == code and rr.json().get("ok") is False, f"status={rr.status_code} body={rr.text[:140]}")
            disk2 = json.loads(sf.read_text(encoding="utf-8"))
            check("非法请求未改坏 state.json", disk2["slots"]["slot_a"]["profile_dir"] == r"C:\CleanBrowser\OpenAI_Pro_New" and disk2["slots"]["slot_b"]["label"] == "十一月备用号")

            r = client.post("/api/slot/slot_b/update", json={"created_at": None, "status": "empty", "notes": ""})
            j4 = r.json()
            check("created_at=null 可清空并回到空槽", r.status_code == 200 and j4["slot"]["created_at"] is None and j4["slot"]["nurture_days"] is None and j4["slot"]["status"] == "empty")


# ---------------------------------------------------------------------
# 7. launch API（模拟）
# ---------------------------------------------------------------------
def t_launch_api(tmp: Path) -> None:
    section("7. POST /api/slot/{slot_id}/launch（模拟启动器，不开真实窗口）")
    base = tmp / "api_launch"
    base.mkdir(parents=True)
    sf = base / "state.json"
    profile_b = base / "profiles" / "slot_b_new"
    launched: list[list[str]] = []

    class FakeProc:
        pid = 4321

    def fake_launcher(cmd: list[str]) -> FakeProc:
        launched.append(list(cmd))
        return FakeProc()

    with patched(STATE_FILE=sf, CODEX_ROOT=base / "no_codex", CODEX_ROAMING_DIR=base / "no_appdata"):
        with make_client() as client:
            st = A.load_state()
            st["slots"]["slot_b"]["profile_dir"] = str(profile_b)
            A.save_state(st)

            with patched(probe_tcp=lambda h, p, timeout=1.0: False, LAUNCHER=fake_launcher):
                r = client.post("/api/slot/slot_b/launch")
                body = r.json()
                expect_eq("代理不通 → HTTP 409", r.status_code, 409)
                expect_eq("代理不通 → 精确错误文案", body.get("error"), "代理 127.0.0.1:17890 未运行，已阻止启动以防直连泄露 IP")
                check("代理不通 → 未调用启动器、未建目录、open_count 不变", launched == [] and not profile_b.exists() and A.load_state()["slots"]["slot_b"]["open_count"] == 0)

            with patched(probe_tcp=lambda h, p, timeout=1.0: True, LAUNCHER=fake_launcher):
                r = client.post("/api/slot/slot_b/launch")
                body = r.json()
                expect_eq("代理通 → HTTP 200", r.status_code, 200)
                check("launch 返回 ok / pid / command", body.get("ok") is True and body.get("pid") == 4321 and isinstance(body.get("command"), list))
                cmd = launched[-1] if launched else []
                chrome_path, _src = A.detect_browser()
                expect_eq("启动器只被调用一次", len(launched), 1)
                expect_eq("命令第 0 项为探测到的 Chrome 路径", cmd[0] if cmd else None, chrome_path)
                check("包含 --user-data-dir=<profile_dir>", f"--user-data-dir={profile_b}" in cmd)
                check("启动命令显式绑定本地 HTTP 代理", "--proxy-server=http://127.0.0.1:17890" in cmd)
                check("包含 --no-first-run", "--no-first-run" in cmd)
                check("包含 --no-default-browser-check", "--no-default-browser-check" in cmd)
                check("包含 --force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in cmd)
                expect_eq("最后一项为 https://chatgpt.com", cmd[-1] if cmd else None, "https://chatgpt.com")
                expect_eq("profile_dir 不存在时自动创建", profile_b.is_dir(), True)
                slot = A.load_state()["slots"]["slot_b"]
                ts = slot["last_opened_at"]
                check("last_opened_at 已写入（ISO 本地时间 YYYY-MM-DDTHH:MM:SS）", isinstance(ts, str) and len(ts) == 19 and ts[4] == "-" and ts[10] == "T" and ts[13] == ":", str(ts))
                expect_eq("open_count 0 → 1", slot["open_count"], 1)
                r2 = client.post("/api/slot/slot_b/launch")
                expect_eq("再次 launch → 200 且 open_count=2", (r2.status_code, A.load_state()["slots"]["slot_b"]["open_count"]), (200, 2))
                check("slot_a 完全未受影响", len(launched) == 2 and A.load_state()["slots"]["slot_a"]["open_count"] == 0)
                r3 = client.post("/api/slot/slot_zzz/launch")
                expect_eq("未知槽位 launch → 404", r3.status_code, 404)

    cmd = A.build_launch_command(r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\CleanBrowser\OpenAI_Pro_Next", "127.0.0.1", 17890)
    expect_eq(
        "build_launch_command 完整参数顺序",
        cmd,
        [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"--user-data-dir=C:\CleanBrowser\OpenAI_Pro_Next",
            "--proxy-server=http://127.0.0.1:17890",
            "--no-first-run",
            "--no-default-browser-check",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "https://chatgpt.com",
        ],
    )
    fake_edge = base / "msedge.exe"
    fake_edge.write_text("stub", encoding="utf-8")
    with patched(CHROME_CANDIDATES=(str(base / "missing_chrome.exe"),), EDGE_CANDIDATES=(str(fake_edge),)):
        expect_eq("Chrome 不存在时回退 Edge", A.detect_browser(), (str(fake_edge), "edge"))
    expect_eq("本机实际探测到 Chrome", A.detect_browser(), (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "chrome"))

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    expect_eq("probe_tcp 对监听中的端口返回 True", A.probe_tcp("127.0.0.1", port), True)
    srv.close()
    expect_eq("probe_tcp 对已关闭端口返回 False", A.probe_tcp("127.0.0.1", port), False)


# ---------------------------------------------------------------------
# 8. retire-and-promote
# ---------------------------------------------------------------------
def build_retire_env(base: Path, name: str) -> dict[str, Path]:
    root = base / name
    cb = root / "CleanBrowser"
    a_dir = cb / "OpenAI_Pro_New"
    b_dir = cb / "OpenAI_Pro_Next"
    (a_dir / "Default").mkdir(parents=True)
    (a_dir / "Default" / "Cookies").write_text("a-cookie", encoding="utf-8")
    (a_dir / "Local State").write_text("{}", encoding="utf-8")
    b_dir.mkdir(parents=True)
    (b_dir / "keep.txt").write_text("slot-b-profile-keep", encoding="utf-8")
    codex = root / "codex_home"
    appdir = root / "Roaming_Codex"
    codex.mkdir(parents=True)
    appdir.mkdir(parents=True)
    (codex / "installation_id").write_text("11111111-2222-3333-4444-555555555555", encoding="utf-8")
    (codex / ".credentials.json").write_text("{\"token\":\"x\"}", encoding="utf-8")
    (codex / "secrets").mkdir()
    (codex / "secrets" / "s.txt").write_text("secret", encoding="utf-8")
    (codex / "config.toml").write_text("model = 'x'", encoding="utf-8")
    (codex / "sessions").mkdir()
    (codex / "sessions" / "s.jsonl").write_text("{}", encoding="utf-8")
    (codex / "skills").mkdir()
    (codex / "skills" / "k.md").write_text("k", encoding="utf-8")
    (codex / "state.sqlite").write_text("db", encoding="utf-8")
    (appdir / "web").mkdir()
    (appdir / "web" / "cache.bin").write_text("c", encoding="utf-8")
    (appdir / "other.json").write_text("{}", encoding="utf-8")
    return {"cb": cb, "a_dir": a_dir, "b_dir": b_dir, "codex": codex, "appdir": appdir, "state_file": root / "state.json"}


def seed_retire_state(env: dict[str, Path], slot_b_mode: str = "ready") -> None:
    st = A.default_state()
    st["slots"]["slot_a"].update({"profile_dir": str(env["a_dir"]), "open_count": 5, "last_opened_at": "2026-12-20T09:00:00"})
    if slot_b_mode == "ready":
        st["slots"]["slot_b"].update({
            "label": "下月备用号", "profile_dir": str(env["b_dir"]), "status": "nurturing",
            "created_at": "2026-12-20", "notes": "备胎", "open_count": 3, "last_opened_at": "2026-12-25T10:00:00",
        })
    elif slot_b_mode == "empty":
        st["slots"]["slot_b"].update({"profile_dir": str(env["b_dir"]), "status": "empty"})
    A.save_state(st)


def t_retire_guards(tmp: Path) -> None:
    section("8a. retire-and-promote：confirm 校验 / 占用拦截 / 删除路径安全护栏")
    env = build_retire_env(tmp, "retire_guards")
    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=lambda: []):
        with make_client() as client:
            seed_retire_state(env, "ready")
            r = client.post("/api/slot/retire-and-promote")
            check("缺少 confirm → 400", r.status_code == 400 and r.json().get("ok") is False, r.text[:140])
            r = client.post("/api/slot/retire-and-promote", json={"confirm": "true"})
            check("confirm 为字符串 'true' → 400（必须是布尔 true）", r.status_code == 400)
            r = client.post("/api/slot/retire-and-promote", json={"confirm": 1})
            check("confirm 为数字 1 → 400", r.status_code == 400)
            r = client.post("/api/slot/retire-and-promote", json={"confirm": False})
            check("confirm=false → 400", r.status_code == 400)
            check("未确认时任何文件都未删除", env["a_dir"].is_dir() and (env["codex"] / "installation_id").exists() and (env["appdir"] / "web").is_dir())

            busy_cmd = f'"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --user-data-dir="{env["a_dir"]}" https://chatgpt.com'
            with patched(PROCESS_PROVIDER=lambda: [(777, busy_cmd)]):
                r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
                j = r.json()
                expect_eq("Chrome 占用 profile → HTTP 409", r.status_code, 409)
                expect_eq("占用错误文案 = 请先关闭该窗口", j.get("error"), "请先关闭该窗口")
                check("占用时 steps 最后一项为 check_profile_in_use 失败", j["steps"][-1]["step"] == "check_profile_in_use" and j["steps"][-1]["ok"] is False)
                st_after = A.load_state()
                check(
                    "占用时未删目录 / 未清理 Codex / 未改槽位",
                    env["a_dir"].is_dir() and (env["codex"] / "installation_id").exists() and (env["codex"] / "config.toml").exists()
                    and st_after["slots"]["slot_a"]["profile_dir"] == str(env["a_dir"]) and st_after["slots"]["slot_b"]["created_at"] == "2026-12-20",
                )

            st = A.load_state()
            for bad_dir, label in [(str(env["cb"]), "C:\\...\\CleanBrowser 根"), (str(env["b_dir"]), "与 slot_b 相同的目录"), ("", "空字符串"), ("relative\\path", "相对路径")]:
                st["slots"]["slot_a"]["profile_dir"] = bad_dir
                A.save_state(st)
                r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
                check(f"安全护栏拒绝删除 {label} → 400", r.status_code == 400 and r.json().get("ok") is False, f"status={r.status_code} body={r.text[:160]}")
            check("护栏拦截后目录均完好", env["a_dir"].is_dir() and env["b_dir"].is_dir() and (env["cb"] / "OpenAI_Pro_New" / "Default" / "Cookies").exists())


def t_retire_happy(tmp: Path) -> None:
    section("8b. retire-and-promote：完整成功路径（临时目录 + 模拟进程检查）")
    env = build_retire_env(tmp, "retire_happy")
    today = date.today()
    decoys = [
        (556, f'chrome.exe --user-data-dir="{env["a_dir"]}2" https://chatgpt.com'),
        (557, 'chrome.exe --user-data-dir="C:\\CleanBrowser\\SomeOther"'),
    ]
    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=lambda: decoys):
        with make_client() as client:
            seed_retire_state(env, "ready")
            r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
            j = r.json()
            expect_eq("成功路径 → HTTP 200", r.status_code, 200)
            steps = j.get("steps", [])
            check(
                "返回 ok=True 且 6 个步骤按序全部成功",
                j.get("ok") is True
                and [s["step"] for s in steps] == ["validate_slot_a_profile", "validate_slot_b_profile", "check_profile_in_use", "codex_clean", "delete_slot_a_profile", "promote_slot_b"]
                and all(s["ok"] for s in steps),
                json.dumps(steps, ensure_ascii=False)[:400],
            )
            check("前缀相似的 OpenAI_Pro_New2 进程不误判占用，slot_a 目录已整目录删除", not env["a_dir"].exists())
            check("slot_b 原目录保留（整体提升，不移动不删除）", (env["b_dir"] / "keep.txt").read_text(encoding="utf-8") == "slot-b-profile-keep")
            check(
                "Codex 白名单已清理（installation_id / .credentials.json / secrets / web）",
                not (env["codex"] / "installation_id").exists() and not (env["codex"] / ".credentials.json").exists()
                and not (env["codex"] / "secrets").exists() and not (env["appdir"] / "web").exists(),
            )
            check(
                "Codex 保护文件/目录完好（config.toml / sessions / skills / state.sqlite / other.json）",
                (env["codex"] / "config.toml").exists() and (env["codex"] / "sessions" / "s.jsonl").exists()
                and (env["codex"] / "skills" / "k.md").exists() and (env["codex"] / "state.sqlite").exists() and (env["appdir"] / "other.json").exists(),
            )
            clean_step = steps[3]
            check(
                "codex_clean 步骤含逐项结果：14 项核验，deleted=4, failed=0",
                len(clean_step["result"]["results"]) == 14 and clean_step["result"]["deleted"] == 4 and clean_step["result"]["failed"] == 0 and clean_step["result"]["absent"] == 10,
                str({k: clean_step["result"].get(k) for k in ("deleted", "absent", "failed")}),
            )
            st = json.loads(env["state_file"].read_text(encoding="utf-8"))
            a, b = st["slots"]["slot_a"], st["slots"]["slot_b"]
            check(
                "slot_a 已扶正：配置整体来自 slot_b（label/目录/created_at/notes/次数/上次打开）",
                a["label"] == "下月备用号" and a["profile_dir"] == str(env["b_dir"]) and a["created_at"] == "2026-12-20"
                and a["notes"] == "备胎" and a["open_count"] == 3 and a["last_opened_at"] == "2026-12-25T10:00:00",
            )
            check("slot_a：status=active_pro 且 pro_started_at=今天", a["status"] == "active_pro" and a["pro_started_at"] == today.isoformat())
            want_b_dir = str(env["cb"] / f"OpenAI_Pro_Slot_{today.strftime('%Y%m%d')}")
            check(
                "slot_b 重置：空槽 + 新干净目录名 + 计数/日期/备注清零",
                b["label"] == "下月接班备用号" and b["status"] == "empty" and b["profile_dir"] == want_b_dir
                and b["created_at"] is None and b["pro_started_at"] is None and b["last_opened_at"] is None
                and b["open_count"] == 0 and b["notes"] == "",
                json.dumps(b, ensure_ascii=False),
            )
            check("新 slot_b 目录尚未创建（留待下次 launch 时创建）", not os.path.exists(want_b_dir))
            check("state.json 原子写入无临时文件残留", [p.name for p in env["state_file"].parent.iterdir() if p.name.startswith(".state.")] == [])

            sj = client.get("/api/status").json()
            check("扶正后 status：slot_a.elapsed_days=0 且未到第 4 周", sj["slots"]["slot_a"]["elapsed_days"] == 0 and sj["slots"]["slot_a"]["week4_cashout_ready"] is False)
            check("扶正后 status：slot_a.profile_exists=True（原 slot_b 目录）", sj["slots"]["slot_a"]["profile_exists"] is True and sj["slots"]["slot_a"]["profile_dir"] == str(env["b_dir"]))
            check("扶正后 status：slot_b 空槽且无 Codex 残留", sj["slots"]["slot_b"]["nurture_days"] is None and sj["codex_residue_files"] == [])

            (env["cb"] / f"OpenAI_Pro_Slot_{today.strftime('%Y%m%d')}").mkdir()
            got = A._next_clean_profile_dir(today, taken=[str(env["b_dir"])])
            expect_eq("同名新目录已存在时自动加 _2 后缀", os.path.basename(got), f"OpenAI_Pro_Slot_{today.strftime('%Y%m%d')}_2")


def t_retire_empty_b(tmp: Path) -> None:
    section("8c. retire-and-promote：slot_b 为空时仅退役 slot_a")
    env = build_retire_env(tmp, "retire_empty_b")
    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=lambda: []):
        with make_client() as client:
            seed_retire_state(env, "empty")
            r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
            j = r.json()
            expect_eq("slot_b 为空 → HTTP 200", r.status_code, 200)
            last = j["steps"][-1]
            check("promote 步骤 ok=True 但 promoted=False", last["step"] == "promote_slot_b" and last["ok"] is True and last.get("promoted") is False)
            check("slot_a 目录已删除、Codex 已清理、保护文件完好", not env["a_dir"].exists() and not (env["codex"] / "installation_id").exists() and (env["codex"] / "config.toml").exists())
            st = A.load_state()
            a, b = st["slots"]["slot_a"], st["slots"]["slot_b"]
            check("slot_a 标记 retired 且 pro_started_at 清空", a["status"] == "retired" and a["pro_started_at"] is None)
            check("slot_b 保持空槽不变（不重置目录）", b["status"] == "empty" and b["profile_dir"] == str(env["b_dir"]) and b["created_at"] is None and (env["b_dir"] / "keep.txt").exists())


def t_retire_clean_failure(tmp: Path) -> None:
    section("8d. retire-and-promote：Codex 清理失败时中止扶正")
    env = build_retire_env(tmp, "retire_clean_fail")
    lock_path = env["codex"] / ".credentials.json"
    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=lambda: []):
        with make_client() as client:
            seed_retire_state(env, "ready")
            lock = open(lock_path, "rb")
            try:
                r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
                j = r.json()
            finally:
                lock.close()
            expect_eq("清理失败 → HTTP 500", r.status_code, 500)
            check("错误信息说明已中止退役", "已中止退役" in (j.get("error") or ""), str(j.get("error")))
            steps = j.get("steps", [])
            check(
                "步骤：validate → codex_clean 失败 → 不执行 delete/promote",
                [s["step"] for s in steps] == ["validate_slot_a_profile", "validate_slot_b_profile", "check_profile_in_use", "codex_clean"]
                and steps[2]["ok"] is True and steps[3]["ok"] is False,
                str([s["step"] for s in steps]),
            )
            failed_items = [x for x in steps[3]["result"]["results"] if x["status"] == "failed"]
            check(
                "失败项指向被占用的 .credentials.json 且带原因",
                len(failed_items) == 1 and failed_items[0]["path"] == str(lock_path) and bool(failed_items[0]["reason"]),
                str(failed_items)[:200],
            )
            st = A.load_state()
            a, b = st["slots"]["slot_a"], st["slots"]["slot_b"]
            check(
                "slot_b 未被扶正也未被重置",
                b["status"] == "nurturing" and b["profile_dir"] == str(env["b_dir"]) and b["created_at"] == "2026-12-20"
                and (env["b_dir"] / "keep.txt").exists(),
            )
            check("slot_a 未删除且保持原 active_pro 状态（避免不可逆半成品）", a["status"] == "active_pro" and a["pro_started_at"] == "2026-12-28" and a["profile_dir"] == str(env["a_dir"]) and env["a_dir"].exists())
            check("未加锁的白名单项仍已清理，保护文件完好", not (env["codex"] / "installation_id").exists() and lock_path.exists() and (env["codex"] / "config.toml").exists())


# ---------------------------------------------------------------------
# 9. 前端托管 + /api/codex/clean 接口（临时目录）
# ---------------------------------------------------------------------
def t_api_misc(tmp: Path) -> None:
    section("9. 前端托管 + POST /api/codex/clean 接口（临时目录）")
    env = build_retire_env(tmp, "api_misc")
    with patched(STATE_FILE=env["state_file"], CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], CLEAN_BROWSER_DIR=str(env["cb"]), probe_tcp=lambda h, p, timeout=1.0: True):
        with make_client() as client:
            r = client.get("/")
            expect_eq("GET / → 200", r.status_code, 200)
            check("GET / 返回前端 HTML 骨架", "GPT-1Plus1-Manager" in r.text)
            front = frontend_source()
            check("前端 HTML+JS 保留 API 与退役弹窗钩子", "/api/status" in front and "modalRetire" in front)
            expect_eq("GET /favicon.ico → 204", client.get("/favicon.ico").status_code, 204)

            r = client.get("/static/app.js")
            expect_eq("GET /static/app.js → 200", r.status_code, 200)
            check("GET /static/app.js Content-Type 含 text/javascript", "text/javascript" in r.headers.get("content-type", ""), r.headers.get("content-type", ""))
            r = client.get("/static/style.css")
            expect_eq("GET /static/style.css → 200", r.status_code, 200)
            check("GET /static/style.css Content-Type 含 text/css", "text/css" in r.headers.get("content-type", ""), r.headers.get("content-type", ""))
            expect_eq("GET /static/other.js → 404", client.get("/static/other.js").status_code, 404)
            expect_eq("GET /static/../state.json → 404", client.get("/static/../state.json").status_code, 404)
            index_html = (HERE / "index.html").read_text(encoding="utf-8")
            check("index.html 引用拆分后的静态资源", "/static/app.js" in index_html and "/static/style.css" in index_html)

            r = client.post("/api/codex/clean", json={"dry_run": True})
            j = r.json()
            expect_eq("clean dry_run → 200", r.status_code, 200)
            expect_eq(
                "dry_run 只列当前存在的 4 项（installation_id / .credentials.json / secrets / web）",
                sorted(i["name"] for i in j["items"]),
                sorted([".credentials.json", "installation_id", "secrets", "web"]),
            )
            item = [i for i in j["items"] if i["name"] == "installation_id"][0]
            check("dry_run 项含 is_dir / type / size", item["is_dir"] is False and item["type"] == "file" and item["size"] == 36, str(item))
            check("dry_run 不删除任何文件", (env["codex"] / "installation_id").exists() and (env["codex"] / "secrets").is_dir())

            r = client.post("/api/codex/clean", json={"dry_run": "yes"})
            expect_eq("dry_run 非布尔 → 400", r.status_code, 400)

            r = client.post("/api/codex/clean", json={"dry_run": False})
            j = r.json()
            check("dry_run=false → deleted=4 / absent=10 / failed=0 / ok=True", r.status_code == 200 and j["ok"] is True and j["deleted"] == 4 and j["absent"] == 10 and j["failed"] == 0, str({k: j.get(k) for k in ("ok", "deleted", "absent", "failed")}))
            statuses = {x["name"]: x["status"] for x in j["results"]}
            check(
                "逐项核验：4 项 deleted，其余 10 项 absent",
                sorted(k for k, v in statuses.items() if v == "deleted") == sorted([".credentials.json", "installation_id", "secrets", "web"])
                and sum(1 for v in statuses.values() if v == "absent") == 10 and len(statuses) == 14,
            )
            check(
                "保护文件 config.toml / sessions / skills / state.sqlite / other.json 仍在",
                (env["codex"] / "config.toml").exists() and (env["codex"] / "sessions" / "s.jsonl").exists()
                and (env["codex"] / "skills" / "k.md").exists() and (env["codex"] / "state.sqlite").exists() and (env["appdir"] / "other.json").exists(),
            )
            r = client.post("/api/codex/clean", json={})
            j = r.json()
            check("缺省 body 默认 dry_run=true（安全），此时 count=0", r.status_code == 200 and j["dry_run"] is True and j["count"] == 0)


# ---------------------------------------------------------------------
# 10. 桌面端入口 desktop_app 的纯函数（不拉起窗口 / 不碰 18990 真实服务）
# ---------------------------------------------------------------------
def t_desktop_app(tmp: Path) -> None:
    section("10. desktop_app 纯函数（探测 / 接管关机 / 图标资产）")
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    import desktop_app as D

    expect_eq("desktop_app 可导入（pywebview 懒加载，未安装也可导入）且窗口标题正确", D.WINDOW_TITLE, "GPT-1Plus1-Manager")
    check("窗口初始 1280×860 / 最小 960×640", (D.WINDOW_WIDTH, D.WINDOW_HEIGHT) == (1280, 860) and tuple(D.WINDOW_MIN_SIZE) == (960, 640))
    expect_eq("单实例 Mutex 名固定", D.MUTEX_NAME, r"Local\GPT1Plus1Manager.DesktopApp")
    check("focus_existing_window 找不到不存在的标题 → False", D.focus_existing_window("__GPT1Plus1_NoSuchWindow__") is False)

    # 未监听的端口 → down
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free_port = s.getsockname()[1]
    s.close()
    expect_eq("probe 未监听端口 → down", D.probe("127.0.0.1", free_port), ("down", None))

    class _Handler(BaseHTTPRequestHandler):
        mode = "own"

        def do_GET(self) -> None:  # noqa: N802
            if self.path != "/api/status":
                self.send_response(404)
                self.end_headers()
                return
            payload = {"app_version": "1.0.0", "slots": {}} if self.mode == "own" else {"hello": "world"}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        state, status = D.probe("127.0.0.1", port)
        check("probe 自家服务（app_version + slots）→ ours", state == "ours" and isinstance(status, dict) and status.get("app_version") == "1.0.0", f"state={state} status={status}")
        _Handler.mode = "other"
        expect_eq("probe 端口被别的程序占用 → foreign", D.probe("127.0.0.1", port), ("foreign", None))
    finally:
        _Handler.mode = "own"
        srv.shutdown()
        srv.server_close()

    check("is_own_service：缺 slots / 缺 app_version / None → False", D.is_own_service({"app_version": "1.0.0"}) is False and D.is_own_service({"slots": {}}) is False and D.is_own_service(None) is False)
    check("is_own_service：app_version + slots → True", D.is_own_service({"app_version": "1.0.0", "slots": {}}) is True)
    check("desktop_app 已移除 attach 模式常量", not hasattr(D, "MODE_ATTACH"))

    raw = TestClient(A.app, base_url="http://127.0.0.1")
    expect_eq("/api/shutdown 缺少自定义头 → 403", raw.post("/api/shutdown").status_code, 403)
    with patched(_SERVER=None):
        r = make_client().post("/api/shutdown")
        body = r.json()
        check(
            "TestClient 下 _SERVER=None → 503 且 ok=false / 错误文案精确",
            r.status_code == 503 and body.get("ok") is False and body.get("error") == "服务不是经 app.py 入口启动，无法自停",
            f"status={r.status_code} body={body}",
        )
    fake_uvicorn = SimpleNamespace(should_exit=False)
    with patched(_SERVER=fake_uvicorn):
        r = make_client().post("/api/shutdown")
        expect_eq("monkeypatch _SERVER 后 /api/shutdown → 200 ok=true", (r.status_code, r.json().get("ok")), (200, True))
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and not fake_uvicorn.should_exit:
            time.sleep(0.02)
        check("0.5s 内 should_exit 被置 True", fake_uvicorn.should_exit is True)
    expect_eq("测试后 _SERVER 已恢复 None", A._SERVER, None)

    class _ShutdownHandler(BaseHTTPRequestHandler):
        deny = False

        def do_POST(self) -> None:  # noqa: N802
            valid = (
                self.path == "/api/shutdown"
                and self.headers.get(A.LOCAL_API_HEADER) == A.LOCAL_API_HEADER_VALUE
                and self.headers.get("Content-Length") == "0"
                and not self.deny
            )
            payload = {"ok": True} if valid else {"ok": False}
            body = json.dumps(payload).encode()
            self.send_response(200 if valid else 403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    shutdown_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ShutdownHandler)
    shutdown_port = shutdown_srv.server_address[1]
    shutdown_thread = threading.Thread(target=shutdown_srv.serve_forever, daemon=True)
    shutdown_thread.start()
    try:
        expect_eq("request_shutdown 路径/自定义头/Content-Length 正确且 200 ok=true → True", D.request_shutdown("127.0.0.1", shutdown_port), True)
        _ShutdownHandler.deny = True
        expect_eq("request_shutdown 收到 403 → False", D.request_shutdown("127.0.0.1", shutdown_port), False)
    finally:
        _ShutdownHandler.deny = False
        shutdown_srv.shutdown()
        shutdown_srv.server_close()
    expect_eq("request_shutdown 连接已关闭端口 → False", D.request_shutdown("127.0.0.1", shutdown_port, timeout=0.3), False)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.05)
    listen_port = listener.getsockname()[1]
    accepting = True

    def accept_loop() -> None:
        while accepting:
            try:
                conn, _addr = listener.accept()
                conn.close()
            except OSError:
                pass

    accept_thread = threading.Thread(target=accept_loop, daemon=True)
    accept_thread.start()
    try:
        expect_eq("wait_port_free 端口监听中且短超时 → False", D.wait_port_free("127.0.0.1", listen_port, timeout=0.25), False)
    finally:
        accepting = False
        listener.close()
        accept_thread.join(timeout=1.0)
    expect_eq("wait_port_free 端口关闭后 → True", D.wait_port_free("127.0.0.1", listen_port, timeout=0.5), True)

    icon = HERE / "app.ico"
    icon_raw = icon.read_bytes() if icon.is_file() else b""
    check("app.ico 存在且为 ICO 头（00 00 01 00）", len(icon_raw) > 1000 and icon_raw[:4] == b"\x00\x00\x01\x00", f"size={len(icon_raw)}")


# ---------------------------------------------------------------------
# 11. 对抗回归：本地 API 防护 / 删除白名单 / 扶正预检 / 前端防重复
# ---------------------------------------------------------------------
def t_adversarial_regressions(tmp: Path) -> None:
    section("11. 对抗回归：本地 API 防护 / 删除白名单 / 扶正预检 / 前端防重复")
    env = build_retire_env(tmp, "adversarial")

    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=lambda: []):
        seed_retire_state(env, "ready")
        raw = TestClient(A.app, base_url="http://127.0.0.1")
        r = raw.post("/api/slot/slot_b/update", content='{"notes":"csrf"}', headers={"Content-Type": "text/plain"})
        expect_eq("缺少自定义头的 text/plain POST（模拟表单 CSRF）→ 403", r.status_code, 403)
        r = raw.post("/api/slot/slot_b/update", json={"notes": "csrf"}, headers={A.LOCAL_API_HEADER: "0"})
        expect_eq("错误自定义头 POST → 403", r.status_code, 403)
        st = A.load_state()
        check("被拦截的 CSRF 请求未修改 state", st["slots"]["slot_b"]["notes"] == "备胎")

        r = raw.get("/api/status", headers={"Host": "evil.example:18990"})
        expect_eq("DNS-rebinding 风格 evil Host → 403", r.status_code, 403)
        r = raw.get("/api/status", headers={"Host": "127.0.0.1.evil.example:18990"})
        expect_eq("127.0.0.1 前缀欺骗 Host → 403", r.status_code, 403)
        local = TestClient(A.app, base_url="http://localhost", headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE})
        expect_eq("localhost Host + 正确头仍可访问", local.get("/api/status").status_code, 200)

        with make_client() as client:
            r = client.post("/api/slot/slot_b/update", json={"notes": "header-ok"})
            check("正确自定义头 POST 正常执行", r.status_code == 200 and A.load_state()["slots"]["slot_b"]["notes"] == "header-ok", f"status={r.status_code}")

    with patched(CLEAN_BROWSER_DIR=str(env["cb"]), BASE_DIR=env["cb"] / "GPT_Manager"):
        for bad, label in [
            (str(tmp / "outside" / "profile"), "CLEAN_BROWSER_DIR 外部路径"),
            (str(env["cb"] / "OpenAI_Pro_New" / "nested"), "非直接子目录"),
            (str(env["cb"] / "GPT_Manager"), "应用项目目录"),
        ]:
            raised = False
            try:
                A.validate_profile_dir_for_delete(bad, other_profile_dirs=[])
            except ValueError:
                raised = True
            check(f"删除护栏拒绝 {label}", raised)
        ok_path = A.validate_profile_dir_for_delete(str(env["a_dir"]), other_profile_dirs=[str(env["b_dir"])])
        expect_eq("删除护栏仍允许 CLEAN_BROWSER_DIR 直接子 profile", ok_path, os.path.normpath(str(env["a_dir"])))

    env2 = build_retire_env(tmp, "adversarial_missing_b")
    shutil.rmtree(env2["b_dir"])
    with patched(STATE_FILE=env2["state_file"], CLEAN_BROWSER_DIR=str(env2["cb"]), CODEX_ROOT=env2["codex"], CODEX_ROAMING_DIR=env2["appdir"], PROCESS_PROVIDER=lambda: []):
        with make_client() as client:
            seed_retire_state(env2, "ready")
            r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
            j = r.json()
            expect_eq("slot_b 目录缺失 → 400 拒绝扶正", r.status_code, 400)
            check(
                "slot_b 目录缺失时在 validate_slot_b_profile 阶段停止",
                [s["step"] for s in j.get("steps", [])] == ["validate_slot_a_profile", "validate_slot_b_profile"] and j["steps"][-1]["ok"] is False,
                str(j.get("steps")),
            )
            check(
                "拒绝扶正前未删除 slot_a、未清理 Codex、state 未变",
                env2["a_dir"].exists() and (env2["codex"] / "installation_id").exists()
                and A.load_state()["slots"]["slot_a"]["profile_dir"] == str(env2["a_dir"]),
            )

    front = frontend_source()
    check("前端 API 请求统一携带 X-GPT-Manager-Request", "X-GPT-Manager-Request" in front)
    check("前端 launch 有 in-flight 防重复点击保护", "launchInFlight" in front and "已忽略重复点击" in front)
    check("前端按钮文案不再把 Edge 回退误称 Chrome", "一键隔离启动浏览器</button>" in front and "一键隔离启动 Chrome</button>" not in front)

    cmd6 = A.build_launch_command("browser.exe", r"C:\CleanBrowser\P", "::1", 17890)
    check("IPv6 代理地址自动加方括号", "--proxy-server=http://[::1]:17890" in cmd6, str(cmd6))


# ---------------------------------------------------------------------
# 12. 原对抗报告回归：B1 / B2 / B3 / B5 / B7
# ---------------------------------------------------------------------
def t_original_adversarial_report(tmp: Path) -> None:
    section("12. 原对抗报告回归：B1 日期 / B2 占用 / B3 路径规范化 / B5 端口 / B7 自证钩子")

    # B1：远期日期必须 400 且不得落盘；即使 state 被手工写坏，status 也不得永久 500。
    state_dir = tmp / "adversarial_b1"
    state_dir.mkdir()
    sf = state_dir / "state.json"
    with patched(STATE_FILE=sf, CODEX_ROOT=state_dir / "no_codex", CODEX_ROAMING_DIR=state_dir / "no_appdata"):
        client = TestClient(
            A.app,
            base_url="http://127.0.0.1",
            headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE},
            raise_server_exceptions=False,
        )
        before = A.load_state()
        r = client.post("/api/slot/slot_b/update", json={"created_at": "9999-12-31", "status": "nurturing"})
        expect_eq("B1 远期 slot_b.created_at=9999-12-31 → 400 拒绝", r.status_code, 400)
        after = A.load_state()
        check("B1 非法日期不得写入 state.json", after["slots"]["slot_b"]["created_at"] == before["slots"]["slot_b"]["created_at"], json.dumps(after["slots"]["slot_b"], ensure_ascii=False))
        r = client.post("/api/slot/slot_a/update", json={"pro_started_at": "9999-12-04"})
        expect_eq("B1 slot_a.pro_started_at=9999-12-04（+28 天溢出）→ 400 拒绝", r.status_code, 400)
        r = client.post("/api/slot/slot_b/update", json={"created_at": "2026-12-20", "status": "nurturing"})
        expect_eq("B1 正常养号日期仍可更新", r.status_code, 200)

        bad = A.load_state()
        bad["slots"]["slot_b"].update({"created_at": "9999-12-31", "status": "nurturing"})
        bad["slots"]["slot_a"]["pro_started_at"] = "9999-12-04"
        A.save_state(bad)
        r = client.get("/api/status")
        check("B1 手工写入坏日期后 GET /api/status 仍不得 500", r.status_code == 200, f"status={r.status_code} body={r.text[:180]}")

    # B2/B3：末尾点/尾空格/verbatim 前缀写法必须按同一真实目录识别占用，且删除校验返回规范路径。
    env = build_retire_env(tmp, "adversarial_b2_b3")
    busy_cmd = f'chrome.exe --user-data-dir="{env["a_dir"]}" https://chatgpt.com'
    provider = lambda: [(777, busy_cmd)]  # noqa: E731
    canonical_a = os.path.normpath(str(env["a_dir"]))
    for spelling, label in [
        (str(env["a_dir"]) + ".", "末尾点"),
        (str(env["a_dir"]) + " ", "尾空格"),
        ((chr(92) * 2 + "?" + chr(92)) + str(env["a_dir"]), "verbatim 前缀"),
        ("//?/" + str(env["a_dir"]).replace("\\", "/"), "正斜杠 verbatim 前缀"),
    ]:
        hits = A.find_processes_using_path(spelling, provider=provider)
        check(f"B2 {label} 非规范 profile_dir 不得绕过占用检测", [h["pid"] for h in hits] == [777], str(hits))

    with patched(CLEAN_BROWSER_DIR=str(env["cb"]), BASE_DIR=env["cb"] / "GPT_Manager"):
        for spelling, label in [
            (str(env["a_dir"]) + ".", "末尾点"),
            (str(env["a_dir"]) + " ", "尾空格"),
            ((chr(92) * 2 + "?" + chr(92)) + str(env["a_dir"]), "verbatim 前缀"),
        ("//?/" + str(env["a_dir"]).replace("\\", "/"), "正斜杠 verbatim 前缀"),
        ]:
            try:
                got = A.validate_profile_dir_for_delete(spelling, other_profile_dirs=[str(env["b_dir"])])
            except ValueError as e:
                got = f"raised: {e}"
            expect_eq(f"B3 删除护栏把{label}写法规范化为同一真实目录", got, canonical_a)
        for bad_path, label in [
            ((chr(92) * 2 + "?" + chr(92) + "C:" + chr(92) + "Windows" + chr(92) + "System32"), "verbatim 受保护路径"),
            ("\\localhost\C$\Windows\System32", "UNC 管理共享"),
            (r"C:\PROGRA~1\Google", "8.3 短名"),
        ]:
            raised = False
            try:
                A.validate_profile_dir_for_delete(bad_path, other_profile_dirs=[])
            except ValueError:
                raised = True
            check(f"B3 删除护栏拒绝 {label}", raised)

    with patched(STATE_FILE=env["state_file"], CLEAN_BROWSER_DIR=str(env["cb"]), CODEX_ROOT=env["codex"], CODEX_ROAMING_DIR=env["appdir"], PROCESS_PROVIDER=provider):
        client = TestClient(
            A.app,
            base_url="http://127.0.0.1",
            headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE},
            raise_server_exceptions=False,
        )
        seed_retire_state(env, "ready")
        st = A.load_state()
        st["slots"]["slot_a"]["profile_dir"] = str(env["a_dir"]) + "."
        A.save_state(st)
        r = client.post("/api/slot/retire-and-promote", json={"confirm": True})
        expect_eq("B2 末尾点 profile_dir 被占用时 retire → 409 而不是强删", r.status_code, 409)
        check("B2 占用拦截后临时 profile 与 Codex 均未被动过", env["a_dir"].is_dir() and (env["codex"] / "installation_id").exists())

    # B5：超出 C long / 端口范围的 proxy_port 只能表现为代理不通，不得让 status 500。
    probe_result: object
    try:
        probe_result = A.probe_tcp("127.0.0.1", 10**30)
    except OverflowError:
        probe_result = "OverflowError"
    expect_eq("B5 probe_tcp(proxy_port=10**30) 返回 False 且不抛 OverflowError", probe_result, False)

    state_dir5 = tmp / "adversarial_b5"
    state_dir5.mkdir()
    sf5 = state_dir5 / "state.json"
    with patched(STATE_FILE=sf5, CODEX_ROOT=state_dir5 / "no_codex", CODEX_ROAMING_DIR=state_dir5 / "no_appdata"):
        st = A.default_state()
        st["proxy_port"] = 10**30
        sf5.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        client = TestClient(
            A.app,
            base_url="http://127.0.0.1",
            headers={A.LOCAL_API_HEADER: A.LOCAL_API_HEADER_VALUE},
            raise_server_exceptions=False,
        )
        r = client.get("/api/status")
        check("B5 state 中 proxy_port=10**30 时 /api/status 仍 200 且 proxy_alive=False", r.status_code == 200 and r.json().get("proxy_alive") is False, f"status={r.status_code} body={r.text[:160]}")

    # B7：data-loaded 是外部验收探针，只有首批状态真的拿到数据后才能置 1。
    front = frontend_source()
    check(
        "B7 data-loaded 只在 refreshStatus 返回真实数据后设置",
        "refreshStatus(false).then(function (data)" in front and "if (!data)" in front and "data-loaded" in front,
    )


# ---------------------------------------------------------------------
# 13. 测试隔离哨兵自身行为
# ---------------------------------------------------------------------
def t_isolation_sentinel(tmp: Path) -> None:
    section("13. 测试隔离哨兵（纯临时目录自测）")
    root = tmp / "sentinel"
    root.mkdir()
    probe_file = root / "probe.txt"
    probe_file.write_text("one", encoding="utf-8")
    paths = [root, probe_file, root / "missing"]
    first = _env_fingerprint(paths)
    second = _env_fingerprint(paths)
    check("隔离哨兵：路径未变化时两次指纹一致", first == second)
    probe_file.write_text("changed", encoding="utf-8")
    third = _env_fingerprint(paths)
    check("隔离哨兵：修改一个文件后检出指纹变化", third != first and third[str(probe_file)] != first[str(probe_file)])


def main() -> int:
    print("GPT-1Plus1-Manager selftest — 全部在临时目录中运行，不触碰真实 state / profile / .codex / 浏览器窗口")
    tmp_root = Path(tempfile.mkdtemp(prefix="gptmgr_selftest_"))
    isolation_paths = _real_isolation_paths()
    isolation_before = _env_fingerprint(isolation_paths)
    try:
        t_state(tmp_root)
        t_days()
        t_core_extract(tmp_root)
        t_whitelist(tmp_root)
        t_codex_clean(tmp_root)
        t_process_match()
        t_update_api(tmp_root)
        t_launch_api(tmp_root)
        t_retire_guards(tmp_root)
        t_retire_happy(tmp_root)
        t_retire_empty_b(tmp_root)
        t_retire_clean_failure(tmp_root)
        t_api_misc(tmp_root)
        t_desktop_app(tmp_root)
        t_adversarial_regressions(tmp_root)
        t_original_adversarial_report(tmp_root)
        t_isolation_sentinel(tmp_root)
    finally:
        isolation_after = _env_fingerprint(isolation_paths)
        changed = [str(path) for path in isolation_paths if isolation_before.get(str(path)) != isolation_after.get(str(path))]
        check("真实环境隔离哨兵：真实 profile / state / Codex 路径前后指纹一致", not changed, "变化项: " + ", ".join(changed))
        shutil.rmtree(tmp_root, ignore_errors=True)
    print("\n" + "=" * 60)
    print(f"selftest 汇总: PASS={_PASS}  FAIL={_FAIL}")
    if _FAILED_NAMES:
        print("失败项:")
        for n in _FAILED_NAMES:
            print("  - " + n)
    print("=" * 60)
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

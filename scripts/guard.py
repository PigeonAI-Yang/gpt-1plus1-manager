#!/usr/bin/env python
"""仓库结构守卫：脱敏检查、行数棘轮与后续结构规则的扩展点。"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
LIMITS_FILE = Path("scripts/guard_limits.json")
PERSONAL_TOKEN = "yang" + "da01"
DEFAULT_PY_LINE_LIMIT = 400
REQUIRED_LIMIT_FILES = ("app.py", "index.html", "selftest.py", "desktop_app.py")
CORE_FORBIDDEN_IMPORTS = frozenset({
    "app",
    "desktop_app",
    "fastapi",
    "uvicorn",
    "starlette",
    "httpx",
    "subprocess",
    "socket",
    "http",
    "webbrowser",
    "webview",
    "threading",
    "ctypes",
    "shutil",
})
CORE_FORBIDDEN_CALL_NAMES = frozenset({"open", "eval", "exec", "__import__", "compile"})
CORE_FORBIDDEN_OS_CALLS = frozenset({"remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace", "makedirs"})
CORE_FORBIDDEN_PATH_CALLS = frozenset({"unlink", "rmdir", "mkdir", "write_text", "write_bytes", "open"})


@dataclass(frozen=True)
class RuleResult:
    ok: bool
    title: str
    details: list[str]


def tracked_files() -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return sorted(line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip())


def count_lines(path: Path) -> int:
    return len(path.read_bytes().splitlines())


def rule_no_personal_identifier() -> RuleResult:
    """所有 tracked 文本文件不得包含个人用户名。"""
    offenders: list[str] = []
    for rel in tracked_files():
        path = ROOT / rel
        try:
            raw = path.read_bytes()
        except OSError as exc:
            offenders.append(f"{rel}: 读取失败 {type(exc).__name__}: {exc}")
            continue
        if b"\x00" in raw:
            continue
        text = raw.decode("utf-8", errors="ignore")
        if PERSONAL_TOKEN in text.lower():
            offenders.append(f"{rel}: 含禁用个人标识")
    return RuleResult(not offenders, "脱敏守卫：tracked 文本文件不含个人用户名", offenders)


def rule_line_ratchet() -> RuleResult:
    """核心大文件只能缩不能胀；未列入棘轮的小型 Python 文件不得超过 400 行。"""
    details: list[str] = []
    limits_path = ROOT / LIMITS_FILE
    try:
        raw_limits = json.loads(limits_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return RuleResult(False, "行数棘轮：无法读取 scripts/guard_limits.json", [f"{type(exc).__name__}: {exc}"])
    if not isinstance(raw_limits, dict) or not all(isinstance(k, str) and isinstance(v, int) for k, v in raw_limits.items()):
        return RuleResult(False, "行数棘轮：scripts/guard_limits.json 必须是 string→int 对象", [])
    limits = {str(k).replace("\\", "/"): int(v) for k, v in raw_limits.items()}

    for rel in REQUIRED_LIMIT_FILES:
        if rel not in limits:
            details.append(f"{rel}: 缺少行数上限配置")

    for rel, limit in sorted(limits.items()):
        path = ROOT / rel
        if not path.is_file():
            details.append(f"{rel}: limits 中列出的文件不存在")
            continue
        lines = count_lines(path)
        if lines > limit:
            details.append(f"{rel}: {lines} 行，超过上限 {limit} 行")

    tracked = tracked_files()
    for rel in tracked:
        if not rel.endswith(".py") or rel == "scripts/guard.py" or rel in limits:
            continue
        lines = count_lines(ROOT / rel)
        if lines > DEFAULT_PY_LINE_LIMIT:
            details.append(f"{rel}: {lines} 行，超过未列入棘轮 Python 文件上限 {DEFAULT_PY_LINE_LIMIT} 行")

    return RuleResult(not details, "行数棘轮：核心文件未超过上限，其他 Python 文件保持小型化", details)


def _forbidden_core_module(name: str) -> str | None:
    for forbidden in sorted(CORE_FORBIDDEN_IMPORTS):
        if name == forbidden or name.startswith(forbidden + "."):
            return forbidden
    return None


def _root_name(node: ast.AST) -> str | None:
    cur = node
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    if isinstance(cur, ast.Name):
        return cur.id
    return None


def rule_core_purity_boundary() -> RuleResult:
    """core/*.py 必须保持纯逻辑：不得 import IO/网络/进程依赖，不得直接调用写入或动态执行入口。"""
    details: list[str] = []
    for path in sorted((ROOT / "core").glob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            details.append(f"{rel}: 无法解析 {type(exc).__name__}: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    forbidden = _forbidden_core_module(alias.name)
                    if forbidden is not None:
                        details.append(f"{rel}:{node.lineno}: 禁止 import {alias.name}（命中 {forbidden}）")
            elif isinstance(node, ast.ImportFrom):
                candidates = [node.module] if node.module else []
                if node.level and not node.module:
                    candidates.extend(alias.name for alias in node.names)
                for candidate in candidates:
                    forbidden = _forbidden_core_module(candidate)
                    if forbidden is not None:
                        details.append(f"{rel}:{node.lineno}: 禁止 import {candidate}（命中 {forbidden}）")
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in CORE_FORBIDDEN_CALL_NAMES:
                    details.append(f"{rel}:{node.lineno}: 禁止调用 {func.id}")
                elif isinstance(func, ast.Attribute):
                    if func.attr in CORE_FORBIDDEN_PATH_CALLS:
                        details.append(f"{rel}:{node.lineno}: 禁止调用 Path.{func.attr} 等文件写入/删除方法")
                    else:
                        root = _root_name(func.value)
                        if root == "os" and func.attr in CORE_FORBIDDEN_OS_CALLS:
                            details.append(f"{rel}:{node.lineno}: 禁止调用 os.{func.attr}")
                        elif root == "subprocess":
                            details.append(f"{rel}:{node.lineno}: 禁止调用 subprocess.{func.attr}")
    return RuleResult(not details, "core 纯净边界：core/*.py 无禁用 IO/网络/进程依赖与动态执行调用", details)


INLINE_FRONTEND_BLOCK_RE = re.compile(r"<(script|style)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)


def rule_no_inline_frontend_assets() -> RuleResult:
    """index.html 不得重新长出非空内联 script/style；外链标签之间只允许空白。"""
    rel = "index.html"
    path = ROOT / rel
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return RuleResult(False, "前端不得内联脚本样式：无法读取 index.html", [f"{type(exc).__name__}: {exc}"])

    details: list[str] = []
    for match in INLINE_FRONTEND_BLOCK_RE.finditer(text):
        content = match.group(2)
        if not content.strip():
            continue
        first_non_ws = match.start(2) + len(content) - len(content.lstrip())
        line = text.count("\n", 0, first_non_ws) + 1
        tag = match.group(1).lower()
        details.append(f"{rel}:{line}: 禁止非空内联 <{tag}> 内容块（请放入 static/ 外链文件）")
    return RuleResult(not details, "前端不得内联脚本样式：index.html 无内联 <script>/<style> 内容块", details)

Rule = Callable[[], RuleResult]
RULES: list[Rule] = [
    rule_no_personal_identifier,
    rule_line_ratchet,
    rule_core_purity_boundary,
    rule_no_inline_frontend_assets,
]


def main() -> int:
    failed = 0
    for rule in RULES:
        result = rule()
        print(f"[{'PASS' if result.ok else 'FAIL'}] {result.title}")
        for detail in result.details:
            print(f"  - {detail}")
        if not result.ok:
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

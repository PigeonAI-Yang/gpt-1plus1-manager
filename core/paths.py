"""Windows 路径身份规范化与进程命令行匹配的纯逻辑。"""
from __future__ import annotations

import os
import re
from typing import Any

_USER_DATA_DIR_RE = re.compile(r"--user-data-dir(?:=|\s+)(\"[^\"]+\"|\S+)", re.IGNORECASE)


def strip_windows_verbatim_prefix(path: str) -> str:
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
    p = strip_windows_verbatim_prefix(p)
    p = os.path.normpath(p)
    drive, rest = os.path.splitdrive(p)
    parts = []
    for part in rest.split(os.sep):
        if part not in ("", ".", ".."):
            part = part.rstrip(" .")
        parts.append(part)
    return drive + os.sep.join(parts)


def path_identity_key(path: str) -> str:
    return os.path.normcase(canonicalize_path_for_identity(path))


def find_process_hits(path: str, procs: list[tuple[int, str]]) -> list[dict[str, Any]]:
    """按给定进程命令行列表判断 profile 路径占用（边界匹配，避免误配兄弟目录）。"""
    if not path:
        return []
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
            candidate_key = path_identity_key(match.group(1))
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

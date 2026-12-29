"""Codex 清理白名单常量。"""
from __future__ import annotations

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

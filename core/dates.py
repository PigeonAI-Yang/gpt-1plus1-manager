"""日期解析与槽位派生天数的纯逻辑。"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

SLOT_A_CYCLE_DAYS = 28          # 4 周
SLOT_A_CASHOUT_DAY = 21         # 满 21 天进入第 4 周，可安全出 API 赠金
SLOT_B_NURTURE_DAYS = 14        # 满 14 天养满可接班

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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


def safe_add_days(start_date: date, days: int) -> Optional[str]:
    try:
        return (start_date + timedelta(days=days)).isoformat()
    except OverflowError:
        return None


def _path_never_exists(_path: str) -> bool:
    return False


def enrich_slot(
    slot_id: str,
    slot: dict[str, Any],
    today: date,
    path_exists: Optional[Callable[[str], bool]] = None,
) -> dict[str, Any]:
    """计算槽位派生字段；文件存在性由调用方注入，core 本身不触文件系统。"""
    exists = path_exists or _path_never_exists
    out = dict(slot)
    out["slot_id"] = slot_id
    profile_dir = out.get("profile_dir") or ""
    out["profile_exists"] = bool(profile_dir) and exists(profile_dir)

    if slot_id == "slot_a":
        start = parse_iso_date(out.get("pro_started_at")) or parse_iso_date(out.get("created_at"))
        if start is not None:
            elapsed = max(0, (today - start).days)
            ready = elapsed >= SLOT_A_CASHOUT_DAY
            out["elapsed_days"] = elapsed
            out["days_left_to_4weeks"] = max(0, SLOT_A_CYCLE_DAYS - elapsed)
            out["week4_cashout_ready"] = ready
            out["progress_pct_4weeks"] = round(min(elapsed, SLOT_A_CYCLE_DAYS) / SLOT_A_CYCLE_DAYS * 100, 1)
            out["week4_ready_date"] = safe_add_days(start, SLOT_A_CASHOUT_DAY)
            out["cycle_end_date"] = safe_add_days(start, SLOT_A_CYCLE_DAYS)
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
            out["nurture_ready_date"] = safe_add_days(start, SLOT_B_NURTURE_DAYS)
            out["nurture_badge"] = "已养满：可随时接班" if ready else None
        else:
            out["nurture_days"] = None
            out["days_left_to_nurture"] = None
            out["nurture_ready"] = False
            out["progress_pct_nurture"] = 0.0
            out["nurture_ready_date"] = None
            out["nurture_badge"] = None
    return out

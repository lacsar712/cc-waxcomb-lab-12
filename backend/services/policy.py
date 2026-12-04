# -*- coding: utf-8 -*-
"""蜂场状态策略（蜜检语义，非扣留/贯验/渥堆/色牢度）。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

ALLOWED_STATUS = {
    "hive_registry": {"草稿", "正式", "休蜂"},
    "harvest_shift": {"待开", "采蜜中", "已收工"},
    "comb_sample": {"未抽", "已抽"},
    "extract_batch": {"待摇", "已落桶"},
    "moisture_refract": {"未测", "已测"},
    "adulteration_screen": {"未清", "可疑", "已清", "退蜜"},
    "fill_batch": {"待灌", "灌装中", "已完成", "已出库"},
    "label_seal": {"草稿", "已封存", "作废"},
}

PAGE_HINTS = {
    "hives": "草稿蜂群禁开采蜜班次、禁开水分折射。",
    "harvests": "采蜜中禁改目标波美度；休蜂蜂群禁开班次。",
    "combs": "休蜂期禁抽巢脾；未抽禁摇蜜落桶。",
    "extracts": "摇蜜间隔未满禁再摇；未抽禁落桶。",
    "moistures": "未测禁掺假筛查；草稿蜂群禁折射。",
    "adulterations": "未清或可疑禁灌装；退蜜禁封标签。",
    "fills": "未灌装禁打标签；三项未齐禁灌装。",
    "labels": "草稿不得冒充已封存；已封存禁回改草稿。",
}

MIN_EXTRACT_GAP_HOURS = 72.0
TARGET_BAUM_BAND = (38.0, 45.0)
BRIX_BAND = (15.0, 22.0)


def validate_status(table: str, status: str) -> None:
    allowed = ALLOWED_STATUS.get(table)
    if not allowed:
        raise ValueError(f"未知表 {table}")
    if status not in allowed:
        raise ValueError(f"状态「{status}」非法，允许：{' / '.join(sorted(allowed))}")


def transition_note(table: str, old: str, new: str) -> str:
    return f"{table} 从 {old} 改为 {new}；班次联读须重算。"


def assert_target_baum(value: float) -> None:
    lo, hi = TARGET_BAUM_BAND
    if value < lo or value > hi:
        raise ValueError(f"目标波美须在 {lo}～{hi} 工艺带内")


def assert_brix(value: float) -> None:
    lo, hi = BRIX_BAND
    if value < lo or value > hi:
        raise ValueError(f"糖度须在 {lo}～{hi} 可记档")


def can_open_harvest(hive_status: str | None) -> tuple[bool, str]:
    if hive_status in (None, "草稿"):
        return False, "蜂群未建档禁开采蜜班次"
    if hive_status == "休蜂":
        return False, "休蜂期禁开采蜜班次"
    return True, "可开采蜜班次"


def can_sample_comb(hive_status: str | None, shift_status: str | None) -> tuple[bool, str]:
    if hive_status == "休蜂":
        return False, "休蜂期禁抽巢脾"
    if shift_status not in ("采蜜中", "已收工"):
        return False, "班次未开工禁抽巢脾"
    return True, "可抽巢脾"


def can_extract(comb_status: str | None, gap_hours: float, extract_status: str | None) -> tuple[bool, str]:
    if comb_status != "已抽":
        return False, "巢脾未抽禁摇蜜落桶"
    if extract_status == "已落桶" and gap_hours < MIN_EXTRACT_GAP_HOURS:
        return False, f"距上次摇蜜不足 {MIN_EXTRACT_GAP_HOURS}h 禁再摇"
    return True, "可摇蜜落桶"


def parse_iso_dt(value: Any) -> datetime | None:
    """解析 db.now_iso() 产出的带时区 ISO 时刻；失败返回 None。"""
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def cooling_reading(
    *,
    last_drop_at: Any = None,
    recorded_gap_hours: Any = None,
    now: datetime | None = None,
    required_hours: float = MIN_EXTRACT_GAP_HOURS,
) -> dict[str, Any]:
    """摇蜜冷却刻度的唯一读数（纯规则，不碰库）。

    计时引用优先取桶册中“上次正式已落桶”的服务器时刻 created_at——
    客户端表单自报的 gap_hours 只作对账/无时间戳时的兜底，不作为放行依据，
    避免计时尺与桶册双轨对裂。返回刻度百分比、是否满格、剩余小时与中文拒因。
    """
    required = float(required_hours or MIN_EXTRACT_GAP_HOURS)
    if required <= 0:
        required = MIN_EXTRACT_GAP_HOURS
    now_dt = now or datetime.now(timezone.utc).astimezone()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    at = parse_iso_dt(last_drop_at)
    recorded: float | None = None
    if recorded_gap_hours not in (None, ""):
        try:
            recorded = float(recorded_gap_hours)
        except (TypeError, ValueError):
            recorded = None

    if at is None and recorded is None:
        return {
            "has_prior": False,
            "reference": "none",
            "required_hours": required,
            "elapsed_hours": None,
            "recorded_gap_hours": recorded,
            "scale_pct": 100.0,
            "remaining_hours": 0.0,
            "full": True,
            "code": "cooling_none",
            "reason": "尚无上次正式落桶记录，冷却刻度免计，可首桶落桶",
        }

    if at is not None:
        elapsed = max(0.0, (now_dt - at).total_seconds() / 3600.0)
        reference = "last_drop_at"
    else:
        elapsed = max(0.0, recorded or 0.0)
        reference = "recorded_gap_hours"

    scale_pct = min(100.0, max(0.0, elapsed / required * 100.0))
    full = elapsed + 1e-9 >= required
    remaining = max(0.0, required - elapsed)
    if full:
        reason = (
            f"冷却刻度已满：距上次离心 {elapsed:.1f}h ≥ 下限 {required:.0f}h，"
            "可再离心落桶"
        )
        code = "cooling_full"
    else:
        reason = (
            f"冷却刻度未满：距上次离心 {elapsed:.1f}h / 下限 {required:.0f}h，"
            f"还差 {remaining:.1f}h，禁再离心落桶"
        )
        code = "cooling_not_full"
    return {
        "has_prior": True,
        "reference": reference,
        "required_hours": required,
        "elapsed_hours": round(elapsed, 3),
        "recorded_gap_hours": recorded,
        "scale_pct": round(scale_pct, 1),
        "remaining_hours": round(remaining, 3),
        "full": full,
        "code": code,
        "reason": reason,
    }


def can_redrop(
    comb_status: str | None,
    cooling: dict[str, Any] | None,
) -> tuple[bool, str]:
    """再落桶总闸：巢脾已抽 且 冷却刻度满格（无上次落桶时刻度免计）。"""
    if comb_status != "已抽":
        return False, "巢脾未抽禁摇蜜落桶"
    cooling = cooling or {}
    if not cooling.get("full", False):
        return False, str(cooling.get("reason") or f"冷却刻度未满（下限 {MIN_EXTRACT_GAP_HOURS}h）禁再摇")
    return True, str(cooling.get("reason") or "齐套：巢脾已抽且冷却刻度满格，可再落桶")


def can_refract(hive_status: str | None, moisture_status: str | None) -> tuple[bool, str]:
    if hive_status == "草稿":
        return False, "草稿蜂群禁开水分折射"
    return True, "可开水分折射"


def can_screen_adulteration(moisture_status: str | None) -> tuple[bool, str]:
    if moisture_status != "已测":
        return False, "水分未测禁掺假筛查"
    return True, "可开掺假筛查"


def can_open_fill(adul_status: str | None, comb_ok: bool, moisture_ok: bool, screen_ok: bool) -> tuple[bool, str]:
    if adul_status in (None, "未清", "可疑"):
        return False, "掺假未清禁立灌装批"
    if not (comb_ok and moisture_ok and screen_ok):
        return False, "巢脾/水分/掺假三项未齐禁灌装"
    return True, "可立灌装批"


def can_seal_label(fill_status: str | None, adul_status: str | None, label_status: str | None) -> tuple[bool, str]:
    if adul_status == "退蜜":
        return False, "退蜜判定禁封标签"
    if fill_status not in ("已完成", "灌装中"):
        return False, "未灌装禁打标签封存"
    if label_status == "已封存":
        return False, "已封存禁回改草稿标签"
    return True, "可封存标签"


def policy_bundle() -> dict[str, Any]:
    return {
        "allowed_status": {k: sorted(v) for k, v in ALLOWED_STATUS.items()},
        "page_hints": [{"slug": k, "hint": v} for k, v in PAGE_HINTS.items()],
        "min_extract_gap_hours": MIN_EXTRACT_GAP_HOURS,
        "target_baum_band": list(TARGET_BAUM_BAND),
        "brix_band": list(BRIX_BAND),
        "note": "本台不使用扣留匣/齐套贯验/放行证/轧染/渥堆/溶样插标语义。",
    }

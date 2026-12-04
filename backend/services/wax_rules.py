# -*- coding: utf-8 -*-
"""蜂场主链 readiness：把联读快照翻成中文可点结论。

摇蜜冷却刻度（SH 闸）以 hive_gate/extract_svc 拼装的 snap["cooling"]
为准：它只读桶册里上次“已落桶”的服务器离心时刻，不看最新一行是不是
“待摇”草稿，也不信表单自报间隔，因此未满时齐套灯必须为 red。
"""
from __future__ import annotations
from typing import Any

from services.policy import (
    MIN_EXTRACT_GAP_HOURS,
    can_extract,
    can_open_fill,
    can_open_harvest,
    can_refract,
    can_sample_comb,
    can_screen_adulteration,
    can_seal_label,
)


def _st(row: dict[str, Any] | None, key: str = "status") -> str | None:
    if not row:
        return None
    return str(row.get(key) or "") or None


def readiness_from_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    hive = snap.get("hive") or {}
    shift = snap.get("shift") or {}
    comb = snap.get("comb") or {}
    extract = snap.get("extract") or {}
    moisture = snap.get("moisture") or {}
    adul = snap.get("adulteration") or {}
    fill = snap.get("fill") or {}
    label = snap.get("label") or {}
    cooling = snap.get("cooling") or None

    checks: list[dict[str, Any]] = []
    harv_ok, harv_msg = can_open_harvest(_st(hive))
    checks.append({"code": "open_harvest", "title": "可否开班次", "ok": harv_ok, "detail": harv_msg})

    comb_ok, comb_msg = can_sample_comb(_st(hive), _st(shift))
    checks.append({"code": "sample_comb", "title": "可否抽巢脾", "ok": comb_ok, "detail": comb_msg})

    comb_status = _st(comb)
    if cooling:
        # 新闸路径：冷却刻度读数独立于“最新一行”的状态
        ext_ok = bool(cooling.get("comb_ok", comb_status == "已抽")) and bool(cooling.get("full"))
        if comb_status != "已抽":
            ext_msg = "巢脾未抽禁摇蜜落桶"
        elif not cooling.get("full"):
            ext_msg = str(cooling.get("reason") or "冷却刻度未满禁再摇")
        else:
            ext_msg = "巢脾已抽且冷却刻度满格，可摇蜜落桶"
    else:
        # 兼容手工拼快照的旧调用方
        gap = float(extract.get("gap_hours") or 0) if extract else 0.0
        ext_ok, ext_msg = can_extract(comb_status, gap, _st(extract))
    checks.append({"code": "extract", "title": "可否摇蜜落桶", "ok": ext_ok, "detail": ext_msg})

    ref_ok, ref_msg = can_refract(_st(hive), _st(moisture))
    checks.append({"code": "refract", "title": "可否折射", "ok": ref_ok, "detail": ref_msg})

    scr_ok, scr_msg = can_screen_adulteration(_st(moisture))
    checks.append({"code": "adulteration", "title": "可否筛查", "ok": scr_ok, "detail": scr_msg})

    fill_ok, fill_msg = can_open_fill(
        _st(adul),
        _st(comb) == "已抽",
        _st(moisture) == "已测",
        _st(adul) in ("已清", "退蜜"),
    )
    checks.append({"code": "fill", "title": "可否灌装", "ok": fill_ok, "detail": fill_msg})

    seal_ok, seal_msg = can_seal_label(_st(fill), _st(adul), _st(label))
    checks.append({"code": "seal_label", "title": "可否封标签", "ok": seal_ok, "detail": seal_msg})

    # 摇蜜冷却刻度灯：未满即红，禁止把未满涂成可再落绿
    if cooling:
        required = float(cooling.get("required_hours") or MIN_EXTRACT_GAP_HOURS)
        if cooling.get("has_prior"):
            pct = float(cooling.get("scale_pct") or 0.0)
            elapsed = cooling.get("elapsed_hours")
            elapsed_txt = f"{float(elapsed):.1f}h" if elapsed is not None else "—"
            gap_ok = bool(cooling.get("full"))
            gap_detail = (
                f"冷却刻度 {pct:.0f}%（距上次离心 {elapsed_txt} / 需 {required:.0f}h，"
                f"参照 {cooling.get('last_extract_no') or '上次落桶'}@{cooling.get('last_drop_at') or '—'}）"
            )
            gap_detail += "：已满格，可再落桶" if gap_ok else "：未满，禁再落桶"
        else:
            gap_ok = True
            gap_detail = "尚无上次正式落桶记录，冷却刻度免计"
    else:
        gap = float(extract.get("gap_hours") or 0) if extract else 0.0
        last_status = _st(extract)
        gap_ok = (not extract) or last_status != "已落桶" or gap >= MIN_EXTRACT_GAP_HOURS
        gap_detail = f"最近间隔 {gap}h，下限 {MIN_EXTRACT_GAP_HOURS}h" if extract else "尚无摇蜜记录"
    checks.append({
        "code": "extract_gap",
        "title": "摇蜜冷却刻度",
        "ok": gap_ok,
        "detail": gap_detail,
    })

    blocked = [c for c in checks if not c["ok"]]
    return {
        "shift_no": snap.get("shift_no"),
        "ready_count": sum(1 for c in checks if c["ok"]),
        "blocked_count": len(blocked),
        "checks": checks,
        "blocked": blocked,
        "cooling": cooling,
        # 灯牌级契约：前端与缺口测试直接读这两个键，红/绿不再歧义
        "extract_lamp": "green" if ext_ok else "red",
        "can_redrop": bool(ext_ok),
        "summary_zh": ("主链可继续" if not blocked else "；".join(c["detail"] for c in blocked[:4])),
    }

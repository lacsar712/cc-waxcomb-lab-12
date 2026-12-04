# -*- coding: utf-8 -*-
"""失败测乙 · SH-南糯-04 离心齐套灯（hive_gate 联读 / policy / wax_rules）。

红象（修复前）：齐套灯把“冷却刻度未满”的班次涂成可再落绿——
readiness 的 extract / extract_gap 检查在最新行是“待摇”或只看
gap_hours 自报值时给出 ok=True，前端灯牌因此假绿。

修复后：联读快照必须带独立冷却刻度读数，摇蜜灯在未满时为 red，
blocked 队列留冷却拒因；刻度满格回溯后才转绿。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from db import connect, ensure_db, now_iso  # noqa: E402
from services import hive_gate  # noqa: E402
from services.policy import MIN_EXTRACT_GAP_HOURS, can_extract, cooling_reading  # noqa: E402

SHIFT_NO = "SH-南糯-04"
HIVE_NO = "HV-南糯-04"
LAST_EXTRACT_NO = "EX-南糯-04-1"


def _seed(data_dir: Path, last_age_hours: float = 0.0, latest_status: str = "已落桶") -> str:
    db.DATA = data_dir
    db.DB_PATH = data_dir / "waxcomb.sqlite3"
    data_dir.mkdir(parents=True, exist_ok=True)
    ensure_db()
    ts = now_iso()
    last_ts = ts
    if last_age_hours:
        last_ts = (datetime.now(timezone.utc).astimezone()
                   - timedelta(hours=last_age_hours)).isoformat(timespec="seconds")
    with connect() as conn:
        conn.execute(
            "INSERT INTO hive_registry(hive_no, yard, frames, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (HIVE_NO, "南糯坝", 24.0, "正式", "南糯蜂场", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO harvest_shift(shift_no, hive_no, target_baum, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (SHIFT_NO, HIVE_NO, 41.5, "采蜜中", "计时 SH-南糯-04", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO comb_sample(sample_no, shift_no, cells_pct, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ("CB-南糯-04", SHIFT_NO, 92.0, "已抽", "已抽", "fixture", ts, ts),
        )
        # 上次正式落桶（冷却起算点），gap 自报 24h（<72）
        conn.execute(
            "INSERT INTO extract_batch(extract_no, shift_no, kg, gap_hours, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (LAST_EXTRACT_NO, SHIFT_NO, 120.0, 24.0, "已落桶", "上次离心", "摇蜜员甲", last_ts, last_ts),
        )
        if latest_status == "待摇":
            # 最新一行是待摇草稿时，旧灯只看最新行会把间隔孔漏成绿
            conn.execute(
                "INSERT INTO extract_batch(extract_no, shift_no, kg, gap_hours, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                ("EX-南糯-04-D0", SHIFT_NO, 0.0, 24.0, "待摇", "间隔未满草稿", "fixture", ts, ts),
            )
        conn.commit()
    return last_ts


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    data_dir = tmp_path / "waxcomb-data"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    last_ts = _seed(data_dir)
    return {"dir": data_dir, "last_ts": last_ts}


def _check(readiness, code: str) -> dict:
    return next(c for c in readiness["checks"] if c["code"] == code)


def test_gap_b_snapshot_carries_separate_cooling_scale(lab):
    snap = hive_gate.snapshot(SHIFT_NO)
    cooling = snap.get("cooling")
    assert cooling is not None
    assert cooling["shift_no"] == SHIFT_NO
    assert cooling["has_prior"] is True
    assert cooling["full"] is False
    assert cooling["scale_pct"] < 100.0
    assert cooling["required_hours"] == MIN_EXTRACT_GAP_HOURS
    assert cooling["last_extract_no"] == LAST_EXTRACT_NO
    assert cooling["last_drop_at"] == lab["last_ts"]


def test_gap_b_extract_lamp_must_be_red_when_scale_not_full(lab):
    """失败测乙主断言：齐套灯不得把未满涂成可再落绿。"""
    readiness = hive_gate.snapshot(SHIFT_NO)["readiness"]
    ext = _check(readiness, "extract")
    gap = _check(readiness, "extract_gap")
    assert ext["ok"] is False, ext
    assert gap["ok"] is False, gap
    # 灯牌级契约：前端据此渲染红/绿
    assert readiness.get("extract_lamp") == "red"
    assert readiness.get("can_redrop") is False
    blocked_text = "；".join(c["detail"] for c in readiness["blocked"])
    assert "冷却" in blocked_text or "间隔" in blocked_text
    assert "72" in blocked_text


def test_gap_b_false_green_hole_when_latest_row_is_draft(tmp_path, monkeypatch):
    """最新行是“待摇”草稿、上一条才是已落桶时，灯同样不许绿。"""
    data_dir = tmp_path / "waxcomb-draft"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed(data_dir, latest_status="待摇")
    readiness = hive_gate.snapshot(SHIFT_NO)["readiness"]
    assert readiness.get("extract_lamp") == "red"
    assert _check(readiness, "extract")["ok"] is False
    assert readiness["cooling"]["last_extract_no"] == LAST_EXTRACT_NO


def test_gap_b_lamp_turns_green_only_when_scale_full(tmp_path, monkeypatch):
    data_dir = tmp_path / "waxcomb-full"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed(data_dir, last_age_hours=80.0)
    snap = hive_gate.snapshot(SHIFT_NO)
    readiness = snap["readiness"]
    assert snap["cooling"]["full"] is True
    assert _check(readiness, "extract")["ok"] is True
    assert _check(readiness, "extract_gap")["ok"] is True
    assert readiness.get("extract_lamp") == "green"
    assert readiness.get("can_redrop") is True


def test_gap_b_policy_legacy_rule_still_holds():
    ok, msg = can_extract("已抽", 24.0, "已落桶")
    assert ok is False and "72" in msg
    ok, _ = can_extract("已抽", 80.0, "已落桶")
    assert ok is True
    ok, _ = can_extract("未抽", 80.0, "已落桶")
    assert ok is False


def test_gap_b_cooling_reading_math():
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    fresh = (now - timedelta(hours=24)).isoformat(timespec="seconds")
    reading = cooling_reading(last_drop_at=fresh, recorded_gap_hours=24.0, now=now)
    assert reading["full"] is False
    assert abs(reading["elapsed_hours"] - 24.0) < 0.01
    assert 0 < reading["scale_pct"] < 100
    assert reading["remaining_hours"] == pytest.approx(48.0, abs=0.1)
    assert "未满" in reading["reason"]

    old = (now - timedelta(hours=80)).isoformat(timespec="seconds")
    full = cooling_reading(last_drop_at=old, recorded_gap_hours=80.0, now=now)
    assert full["full"] is True
    assert full["scale_pct"] == 100.0
    assert "满" in full["reason"]

    none_reading = cooling_reading(last_drop_at=None, recorded_gap_hours=None, now=now)
    assert none_reading["has_prior"] is False
    assert none_reading["full"] is True

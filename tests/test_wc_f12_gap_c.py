# -*- coding: utf-8 -*-
"""争用失败测 · SH-南糯-04 同一冷却窗两端抢再落（race_wc_gap_12 同骨）。

红象（修复前）：两个摇蜜员在同一冷却窗内同窗点“再落桶”，check-then-insert
无串行化，两条正式 extract_batch 叠写（桶次双份、账实偏了）。

修复后：落桶写口以 BEGIN IMMEDIATE 事务内复校冷却刻度，同一班次的
检查+落桶串行化——
  * 未满窗内双抢：两路皆拒，正式桶次零增、无叠写行；
  * 满格窗内双抢：恰一路落账，另一路在事务内看到新离心时刻后被拒，
    正式行只多一条，绝不双记。
"""
from __future__ import annotations

import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from db import connect, ensure_db, now_iso  # noqa: E402
from services import extract_svc  # noqa: E402

SHIFT_NO = "SH-南糯-04"
HIVE_NO = "HV-南糯-04"
LAST_EXTRACT_NO = "EX-南糯-04-1"


def _seed(data_dir: Path, last_age_hours: float = 0.0) -> None:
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
            (SHIFT_NO, HIVE_NO, 41.5, "采蜜中", "SH-南糯-04 争用", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO comb_sample(sample_no, shift_no, cells_pct, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ("CB-南糯-04", SHIFT_NO, 92.0, "已抽", "已抽", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO extract_batch(extract_no, shift_no, kg, gap_hours, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (LAST_EXTRACT_NO, SHIFT_NO, 120.0, 24.0, "已落桶", "上次离心", "摇蜜员甲", last_ts, last_ts),
        )
        conn.commit()


def _official_rows():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM extract_batch WHERE shift_no=? AND status='已落桶' ORDER BY id",
            (SHIFT_NO,),
        ).fetchall()]


def _race(fn_a, fn_b):
    """两路在屏障后同时发起，返回 (outcomes_a, outcomes_b)，outcome 为 ('ok', item) 或 ('err', str)。"""
    barrier = threading.Barrier(2)
    results: dict[str, tuple] = {}

    def worker(tag, fn):
        barrier.wait()
        try:
            results[tag] = ("ok", fn())
        except Exception as e:  # noqa: BLE001 - 测试要收集两路结局
            results[tag] = ("err", type(e).__name__ + ":" + str(e))

    ta = threading.Thread(target=worker, args=("A", fn_a), name="extractor-A")
    tb = threading.Thread(target=worker, args=("B", fn_b), name="extractor-B")
    ta.start(); tb.start(); ta.join(30); tb.join(30)
    assert not ta.is_alive() and not tb.is_alive(), "争用线程超时"
    return results["A"], results["B"]


def _payload(no: str, kg: float) -> dict:
    return {"extract_no": no, "shift_no": SHIFT_NO, "kg": kg,
            "gap_hours": 24.0, "status": "已落桶", "note": "同窗抢再落", "actor": "摇蜜员"}


def test_gap_c_not_full_window_dual_race_writes_no_double_row(tmp_path, monkeypatch):
    """争用失败测主断言：同一未满冷却窗两端抢再落 -> 不得叠出双写行。"""
    data_dir = tmp_path / "waxcomb-race-notfull"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed(data_dir)
    assert len(_official_rows()) == 1

    out_a, out_b = _race(
        lambda: extract_svc.redrop_bucket(_payload("EX-南糯-04-RACE-A", 110.0), "摇蜜员甲"),
        lambda: extract_svc.redrop_bucket(_payload("EX-南糯-04-RACE-B", 112.0), "摇蜜员乙"),
    )
    # 未满窗：两路都必须被闸拒
    assert out_a[0] == "err", out_a
    assert out_b[0] == "err", out_b
    assert "ExtractGateError" in out_a[1] or "冷却" in out_a[1]
    assert "ExtractGateError" in out_b[1] or "冷却" in out_b[1]

    rows = _official_rows()
    assert len(rows) == 1, [r["extract_no"] for r in rows]
    assert rows[0]["extract_no"] == LAST_EXTRACT_NO
    all_nos = [r["extract_no"] for r in extract_svc.list_items(500)]
    assert "EX-南糯-04-RACE-A" not in all_nos
    assert "EX-南糯-04-RACE-B" not in all_nos


def test_gap_c_legacy_create_item_race_also_serialized(tmp_path, monkeypatch):
    """旧写口 create_item 在双路争用下同样不得叠写（红象的原始入口）。"""
    data_dir = tmp_path / "waxcomb-race-legacy"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed(data_dir)

    out_a, out_b = _race(
        lambda: extract_svc.create_item(_payload("EX-南糯-04-LEG-A", 110.0), "摇蜜员甲"),
        lambda: extract_svc.create_item(_payload("EX-南糯-04-LEG-B", 112.0), "摇蜜员乙"),
    )
    assert out_a[0] == "err", out_a
    assert out_b[0] == "err", out_b
    rows = _official_rows()
    assert len(rows) == 1
    assert {r["extract_no"] for r in rows} == {LAST_EXTRACT_NO}


def test_gap_c_full_window_dual_race_exactly_one_row(tmp_path, monkeypatch):
    """满格窗双抢：恰一路成功落账，另一路事务内复校被拒，正式行只增一条。"""
    data_dir = tmp_path / "waxcomb-race-full"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed(data_dir, last_age_hours=80.0)

    out_a, out_b = _race(
        lambda: extract_svc.redrop_bucket(_payload("EX-南糯-04-FULL-A", 110.0), "摇蜜员甲"),
        lambda: extract_svc.redrop_bucket(_payload("EX-南糯-04-FULL-B", 112.0), "摇蜜员乙"),
    )
    outcomes = [out_a, out_b]
    successes = [o for o in outcomes if o[0] == "ok"]
    failures = [o for o in outcomes if o[0] == "err"]
    assert len(successes) == 1, outcomes
    assert len(failures) == 1, outcomes
    # 落败一路必须是冷却闸拒（而不是 sqlite 锁错误）
    assert "ExtractGateError" in failures[0][1] or "冷却" in failures[0][1]

    rows = _official_rows()
    assert len(rows) == 2, [r["extract_no"] for r in rows]
    raced = {r["extract_no"] for r in rows if r["extract_no"].startswith("EX-南糯-04-FULL-")}
    assert len(raced) == 1
    # 账实一致：桶册行数 == 汇总正式桶次
    summary = extract_svc.summarize()
    assert summary["by_status"].get("已落桶", 0) == len(
        [r for r in extract_svc.list_items(500) if r["status"] == "已落桶"]
    )

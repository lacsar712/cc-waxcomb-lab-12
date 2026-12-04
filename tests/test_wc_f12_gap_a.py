# -*- coding: utf-8 -*-
"""失败测甲 · SH-南糯-04（南糯蜂场离心计时）。

工单钉死的闸：摇蜜冷却刻度未满时，禁止再离心落桶。
红象（修复前）：extract_svc 写口不读冷却刻度，刻度未满仍写出第二条
正式 extract_batch 行，正式桶次上涨；拒因无处留。

本文件先复现红，修复后应全绿：
  1. 刻度未满走既有 create_item 落桶 -> 必须拒写，正式桶次零增；
  2. 专用 redrop_bucket 写口 -> 抛 ExtractGateError，拒因可读，
     落桶详情对得上上次离心时刻（EX-南糯-04-1 / created_at）；
  3. 把待摇行回刷成已落桶的旁路同样被闸；
  4. HTTP POST /api/extracts/redrop 返回 400 + 拒因，列表零增；
  5. 刻度满格（上次离心回溯 80h）后允许且只允许写出一条正式桶。
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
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


def _seed_sh_nannuo_04(data_dir: Path, last_age_hours: float = 0.0,
                       gap_hours: float = 24.0, draft: bool = True) -> str:
    """搭 SH-南糯-04 离心席夹具：正式蜂群 + 采蜜班次 + 已抽巢脾 + 上次正式落桶。

    last_age_hours>0 时把上次落桶的服务器时刻回溯，用来造“刻度满格”。
    返回上次落桶时刻字符串。
    """
    db.DATA = data_dir
    db.DB_PATH = data_dir / "waxcomb.sqlite3"
    data_dir.mkdir(parents=True, exist_ok=True)
    ensure_db()
    ts = now_iso()
    last_ts = ts
    if last_age_hours:
        from datetime import datetime, timedelta, timezone
        last_ts = (datetime.now(timezone.utc).astimezone()
                   - timedelta(hours=last_age_hours)).isoformat(timespec="seconds")
    with connect() as conn:
        conn.execute(
            "INSERT INTO hive_registry(hive_no, yard, frames, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (HIVE_NO, "南糯坝", 24.0, "正式", "南糯蜂场离心席", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO harvest_shift(shift_no, hive_no, target_baum, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (SHIFT_NO, HIVE_NO, 41.5, "采蜜中", "SH-南糯-04 离心计时", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO comb_sample(sample_no, shift_no, cells_pct, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ("CB-南糯-04", SHIFT_NO, 92.0, "已抽", "巢脾抽检已抽", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO extract_batch(extract_no, shift_no, kg, gap_hours, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (LAST_EXTRACT_NO, SHIFT_NO, 120.0, float(gap_hours), "已落桶",
             "上次离心落桶（冷却刻度起算）", "摇蜜员甲", last_ts, last_ts),
        )
        if draft:
            conn.execute(
                "INSERT INTO extract_batch(extract_no, shift_no, kg, gap_hours, status, note, actor, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                ("EX-南糯-04-D0", SHIFT_NO, 0.0, 0.0, "待摇", "待摇草稿行",
                 "fixture", ts, ts),
            )
        conn.commit()
    return last_ts


def _official_count(shift_no: str = SHIFT_NO) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM extract_batch WHERE shift_no=? AND status='已落桶'",
            (shift_no,),
        ).fetchone()["c"]


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    data_dir = tmp_path / "waxcomb-data"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    last_ts = _seed_sh_nannuo_04(data_dir)
    return {"dir": data_dir, "last_ts": last_ts}


def _redrop_payload(extract_no: str = "EX-南糯-04-2", **over) -> dict:
    body = {
        "extract_no": extract_no,
        "shift_no": SHIFT_NO,
        "kg": 118.5,
        "gap_hours": 24.0,
        "status": "已落桶",
        "note": "冷却未满再点落桶",
        "actor": "摇蜜员乙",
    }
    body.update(over)
    return body


def test_gap_a_fixture_reads_scale_not_full(lab):
    cooling = extract_svc.cooling_for_shift(SHIFT_NO)
    assert cooling["has_prior"] is True
    assert cooling["full"] is False
    assert cooling["scale_pct"] < 100.0
    assert cooling["last_extract_no"] == LAST_EXTRACT_NO
    assert cooling["last_drop_at"] == lab["last_ts"]
    assert cooling["can_redrop"] is False


def test_gap_a_create_item_not_full_must_not_write_and_count_never_grows(lab):
    """失败测甲主断言：刻度未满仍写出再落桶且上涨 = 红；修复后必须拒写、零增。"""
    before = _official_count()
    assert before == 1
    with pytest.raises(extract_svc.ExtractGateError) as exc:
        extract_svc.create_item(_redrop_payload(), "摇蜜员乙")
    msg = str(exc.value)
    assert "冷却" in msg or "刻度" in msg
    assert "72" in msg
    assert _official_count() == before == 1
    # 摇蜜列表里不得出现第二条正式桶行
    nos = [r["extract_no"] for r in extract_svc.list_items(500) if r["shift_no"] == SHIFT_NO]
    assert "EX-南糯-04-2" not in nos
    assert LAST_EXTRACT_NO in nos


def test_gap_a_redrop_bucket_keeps_reject_reason_and_last_centrifuge_ref(lab):
    with pytest.raises(extract_svc.ExtractGateError) as exc:
        extract_svc.redrop_bucket(_redrop_payload(), "摇蜜员乙")
    gate = exc.value.gate or {}
    assert gate.get("ok") is False
    cooling = gate.get("cooling") or {}
    assert cooling.get("last_extract_no") == LAST_EXTRACT_NO
    assert cooling.get("last_drop_at") == lab["last_ts"]
    assert cooling.get("full") is False
    # 拒因文本要能直接留在摇蜜条上
    assert "未满" in str(exc.value)
    assert _official_count() == 1


def test_gap_a_status_flip_back_to_dropped_is_gated_too(lab):
    """待摇行回刷成已落桶不得绕闸（拒回刷旁路）。"""
    with connect() as conn:
        draft_id = conn.execute(
            "SELECT id FROM extract_batch WHERE extract_no='EX-南糯-04-D0'"
        ).fetchone()["id"]
    with pytest.raises(extract_svc.ExtractGateError):
        extract_svc.update_status(draft_id, "已落桶", "摇蜜员乙")
    row = extract_svc.get_item(draft_id)
    assert row["status"] == "待摇"
    assert _official_count() == 1


def test_gap_a_full_scale_allows_exactly_one_official_redrop(tmp_path, monkeypatch):
    """对照绿径：刻度满格（距上次离心 80h）后再落桶放行，且正式行只写一条。"""
    data_dir = tmp_path / "waxcomb-full"
    monkeypatch.setenv("WAXCOMB_DATA", str(data_dir))
    _seed_sh_nannuo_04(data_dir, last_age_hours=80.0)
    verdict = extract_svc.evaluate_drop_gate(SHIFT_NO)
    assert verdict["ok"] is True
    assert verdict["cooling"]["full"] is True
    result = extract_svc.redrop_bucket(_redrop_payload("EX-南糯-04-FULL"), "摇蜜员甲")
    item = result["item"]
    assert item["status"] == "已落桶"
    assert item["extract_no"] == "EX-南糯-04-FULL"
    assert float(item["gap_hours"]) >= 71.0
    assert _official_count() == 2
    # 新桶落账后，冷却刻度以新离心时刻重新起算
    cooling = extract_svc.cooling_for_shift(SHIFT_NO)
    assert cooling["last_extract_no"] == "EX-南糯-04-FULL"
    assert cooling["full"] is False


class _HttpServer:
    def __init__(self):
        from socketserver import ThreadingMixIn
        from wsgiref.simple_server import WSGIServer, WSGIRequestHandler
        from app_factory import create_app

        class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
            daemon_threads = True

        self.app = create_app()
        self.httpd = _ThreadingWSGIServer(("127.0.0.1", 0), WSGIRequestHandler)
        self.httpd.set_app(self.app)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()


def _http_json(opener, method: str, url: str, body: dict | None = None):
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def test_gap_a_http_redrop_endpoint_returns_reason_and_zero_growth(lab):
    """离心席真实链路：登录 -> 读刻度确认未满 -> 点再落桶 -> 400 拒因 -> 列表零增。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    with _HttpServer() as srv:
        base = f"http://127.0.0.1:{srv.port}"
        status, body = _http_json(opener, "POST", base + "/api/login",
                                  {"username": "dispatcher", "password": "waxcomb"})
        assert status == 200 and body.get("ok") is True

        status, cooling = _http_json(opener, "GET",
                                     base + "/api/extracts/cooling?shift_no=" + urllib.parse.quote(SHIFT_NO))
        assert status == 200
        assert cooling["full"] is False
        assert cooling["last_extract_no"] == LAST_EXTRACT_NO

        before = _official_count()
        status, rejected = _http_json(opener, "POST", base + "/api/extracts/redrop",
                                      _redrop_payload("EX-南糯-04-HTTP"))
        assert status == 400
        assert "冷却" in rejected.get("error", "") or "刻度" in rejected.get("error", "")
        assert rejected.get("code") == "cooling_not_full" or "cooling" in rejected.get("code", "")

        status, listed = _http_json(opener, "GET", base + "/api/extracts")
        assert status == 200
        nos = [r["extract_no"] for r in listed["items"] if r["shift_no"] == SHIFT_NO]
        assert "EX-南糯-04-HTTP" not in nos
        assert _official_count() == before == 1

        # 既有通用写口（摇蜜页原表单提交）同样被闸
        status2, rejected2 = _http_json(opener, "POST", base + "/api/extracts",
                                         _redrop_payload("EX-南糯-04-FORM"))
        assert status2 == 400
        assert "冷却" in rejected2.get("error", "") or "刻度" in rejected2.get("error", "")
        assert _official_count() == 1

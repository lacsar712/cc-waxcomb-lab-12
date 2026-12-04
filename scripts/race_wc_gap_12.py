#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""race_wc_gap_12 · SH-南糯-04 双路抢再摇脚本（wc-f12 gap 争用闸）。

同一冷却窗内两个摇蜜员同窗点“再落桶”，验证：
  * 刻度未满窗：两路皆被冷却闸拒，正式桶次零增、无叠写行；
  * 刻度满格窗（--window full）：恰一路落账，另一路事务内复校被拒，
    正式桶行只增一条；
  * 摇蜜列表（extract_batch）与间隔详情（/api/extracts/cooling 或
    cooling_for_shift 的上次离心参照）账实一致。

用法：
  python scripts/race_wc_gap_12.py                 # 服务层双线程，临时库复现
  python scripts/race_wc_gap_12.py --mode http      # 进程内起 WSGI 服务，双会话 HTTP 抢
  python scripts/race_wc_gap_12.py --mode http --base-url http://127.0.0.1:13600
  python scripts/race_wc_gap_12.py --window full     # 满格窗双抢（期望恰一路成功）
退出码 0 = 争用不变量成立；1 = 出现双写/账实偏了。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

SHIFT_NO = "SH-南糯-04"
HIVE_NO = "HV-南糯-04"
LAST_EXTRACT_NO = "EX-南糯-04-1"


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def seed_fixture(data_dir: Path, last_age_hours: float = 0.0) -> None:
    """搭 SH-南糯-04：正式蜂群 / 采蜜中班次 / 已抽巢脾 / 上次正式落桶。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["WAXCOMB_DATA"] = str(data_dir)
    import db
    db.DATA = data_dir
    db.DB_PATH = data_dir / "waxcomb.sqlite3"
    db.ensure_db()
    ts = db.now_iso()
    last_ts = ts
    if last_age_hours:
        last_ts = (datetime.now(timezone.utc).astimezone()
                   - timedelta(hours=last_age_hours)).isoformat(timespec="seconds")
    with db.connect() as conn:
        exists = conn.execute("SELECT COUNT(*) c FROM hive_registry WHERE hive_no=?", (HIVE_NO,)).fetchone()["c"]
        if not exists:
            conn.execute(
                "INSERT INTO hive_registry(hive_no,yard,frames,status,note,actor,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (HIVE_NO, "南糯坝", 24.0, "正式", "南糯蜂场离心席", "race_wc_gap_12", ts, ts),
            )
            conn.execute(
                "INSERT INTO harvest_shift(shift_no,hive_no,target_baum,status,note,actor,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (SHIFT_NO, HIVE_NO, 41.5, "采蜜中", "SH-南糯-04 离心计时", "race_wc_gap_12", ts, ts),
            )
            conn.execute(
                "INSERT INTO comb_sample(sample_no,shift_no,cells_pct,status,note,actor,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                ("CB-南糯-04", SHIFT_NO, 92.0, "已抽", "巢脾抽检已抽", "race_wc_gap_12", ts, ts),
            )
            conn.execute(
                "INSERT INTO extract_batch(extract_no,shift_no,kg,gap_hours,status,note,actor,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (LAST_EXTRACT_NO, SHIFT_NO, 120.0, 24.0, "已落桶",
                 "上次离心落桶（冷却刻度起算）", "摇蜜员甲", last_ts, last_ts),
            )
            conn.commit()


def official_rows(data_dir: Path | None = None):
    import db
    if data_dir is not None:
        db.DB_PATH = data_dir / "waxcomb.sqlite3"
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM extract_batch WHERE shift_no=? AND status='已落桶' ORDER BY id",
            (SHIFT_NO,),
        ).fetchall()]


def payload(no: str) -> dict:
    return {
        "extract_no": no,
        "shift_no": SHIFT_NO,
        "kg": 110.0 + (1 if no.endswith("A") else 2),
        "gap_hours": 24.0,
        "status": "已落桶",
        "note": "race_wc_gap_12 同窗抢再落",
        "actor": "摇蜜员",
    }


# ---------------------------------------------------------------------------
# 服务层双线程
# ---------------------------------------------------------------------------

def run_service(window: str, data_dir: Path) -> dict:
    from services import extract_svc
    age = 80.0 if window == "full" else 0.0
    seed_fixture(data_dir, last_age_hours=age)
    before = official_rows(data_dir)
    barrier = threading.Barrier(2)
    outcomes: dict[str, tuple] = {}

    def worker(tag: str, no: str):
        barrier.wait()
        try:
            res = extract_svc.redrop_bucket(payload(no), "摇蜜员" + tag)
            outcomes[tag] = ("ok", res["item"]["extract_no"])
        except Exception as e:  # noqa: BLE001
            outcomes[tag] = ("err", type(e).__name__ + "|" + str(e))

    t_a = threading.Thread(target=worker, args=("A", "EX-RACE12-A"), name="extractor-A")
    t_b = threading.Thread(target=worker, args=("B", "EX-RACE12-B"), name="extractor-B")
    t0 = time.time()
    t_a.start(); t_b.start(); t_a.join(30); t_b.join(30)
    elapsed = time.time() - t0
    rows = official_rows(data_dir)
    cooling = extract_svc.cooling_for_shift(SHIFT_NO)
    return _verdict("service", window, before, rows, outcomes, cooling, elapsed)


# ---------------------------------------------------------------------------
# HTTP 双会话
# ---------------------------------------------------------------------------

class _ThreadingServer:
    def __init__(self, data_dir: Path):
        seed_fixture(data_dir)
        from socketserver import ThreadingMixIn
        from wsgiref.simple_server import WSGIServer, WSGIRequestHandler
        from app_factory import create_app

        class _Server(ThreadingMixIn, WSGIServer):
            daemon_threads = True

        self.httpd = _Server(("127.0.0.1", 0), WSGIRequestHandler)
        self.httpd.set_app(create_app())
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def _opener_with_login(base: str) -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    body = json.dumps({"username": "dispatcher", "password": "waxcomb"}).encode("utf-8")
    req = urllib.request.Request(base + "/api/login", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with op.open(req, timeout=10) as r:
        assert json.loads(r.read().decode("utf-8")).get("ok")
    return op


def _http_post(opener, url: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return e.code, {"error": "non-json response"}


def _http_get(opener, url: str):
    with opener.open(url, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def run_http(base_url: str | None, window: str, data_dir: Path, endpoint: str) -> dict:
    age = 80.0 if window == "full" else 0.0
    own_server = None
    if base_url is None:
        # 自启进程内 WSGI；夹具按 window 造刻度
        seed_fixture(data_dir, last_age_hours=age)
        own_server = _ThreadingServer(data_dir)
        base_url = own_server.__enter__()
    else:
        # 外部服务器：假定其库已由调用方按 window 备好 SH-南糯-04 夹具
        base_url = base_url.rstrip("/")

    try:
        op_a = _opener_with_login(base_url)
        op_b = _opener_with_login(base_url)
        q = urllib.parse.quote(SHIFT_NO)
        cooling_before = _http_get(op_a, base_url + "/api/extracts/cooling?shift_no=" + q)
        listed_before = _http_get(op_a, base_url + "/api/extracts")
        before_rows = [r for r in listed_before.get("items", []) if r.get("shift_no") == SHIFT_NO
                        and r.get("status") == "已落桶"]

        barrier = threading.Barrier(2)
        outcomes: dict[str, tuple] = {}

        def worker(tag: str, op, no: str):
            barrier.wait()
            status, resp = _http_post(op, base_url + endpoint, payload(no))
            if status == 200 and (resp.get("item") or resp.get("ok") or endpoint.endswith("redrop")):
                item_no = (resp.get("item") or {}).get("extract_no") or no
                outcomes[tag] = ("ok", f"HTTP {status} {item_no}")
            else:
                outcomes[tag] = ("err", f"HTTP {status} {resp.get('code','')} {resp.get('error','')}")

        t_a = threading.Thread(target=worker, args=("A", op_a, "EX-RACE12-HTTP-A"))
        t_b = threading.Thread(target=worker, args=("B", op_b, "EX-RACE12-HTTP-B"))
        t0 = time.time()
        t_a.start(); t_b.start(); t_a.join(30); t_b.join(30)
        elapsed = time.time() - t0

        listed_after = _http_get(op_a, base_url + "/api/extracts")
        after_rows = [r for r in listed_after.get("items", []) if r.get("shift_no") == SHIFT_NO
                       and r.get("status") == "已落桶"]
        cooling_after = _http_get(op_a, base_url + "/api/extracts/cooling?shift_no=" + q)
        return _verdict("http:" + endpoint, window, before_rows, after_rows, outcomes,
                        cooling_after, elapsed, cooling_before=cooling_before)
    finally:
        if own_server is not None:
            own_server.__exit__(None, None, None)


# ---------------------------------------------------------------------------
# 判定与报告
# ---------------------------------------------------------------------------

def _verdict(mode: str, window: str, before: list[dict], after: list[dict],
             outcomes: dict[str, tuple], cooling: dict, elapsed: float,
             cooling_before: dict | None = None) -> dict:
    before_nos = {r["extract_no"] for r in before}
    after_nos = {r["extract_no"] for r in after}
    new_nos = sorted(after_nos - before_nos)
    successes = [k for k, v in outcomes.items() if v[0] == "ok"]
    failures = [k for k, v in outcomes.items() if v[0] == "err"]

    if window == "notfull":
        invariant = (len(after) == len(before) == 1
                     and not new_nos
                     and len(successes) == 0 and len(failures) == 2
                     and cooling.get("full") is False)
        expect = "未满窗双抢：两路皆拒、正式桶次零增"
    else:
        invariant = (len(after) == len(before) + 1
                     and len(new_nos) == 1
                     and len(successes) == 1 and len(failures) == 1)
        expect = "满格窗双抢：恰一路落账、另一路复校被拒、正式行只增一条"

    # 账实核对：列表桶册 vs 间隔详情上次参照
    ref_ok = cooling.get("last_extract_no") in after_nos or cooling.get("last_extract_no") == LAST_EXTRACT_NO
    report = {
        "script": "race_wc_gap_12",
        "scenario": "SH-南糯-04",
        "mode": mode,
        "window": window,
        "elapsed_sec": round(elapsed, 3),
        "expect": expect,
        "outcomes": outcomes,
        "official_before": sorted(before_nos),
        "official_after": sorted(after_nos),
        "new_rows": new_nos,
        "cooling_after": {
            "full": cooling.get("full"),
            "scale_pct": cooling.get("scale_pct"),
            "elapsed_hours": cooling.get("elapsed_hours"),
            "required_hours": cooling.get("required_hours"),
            "last_extract_no": cooling.get("last_extract_no"),
            "last_drop_at": cooling.get("last_drop_at"),
            "reason": cooling.get("reason"),
        },
        "ledger_ref_consistent": bool(ref_ok),
        "verdict": "PASS" if invariant and ref_ok else "FAIL",
    }
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="race_wc_gap_12 双路抢再摇")
    ap.add_argument("--mode", choices=["service", "http"], default="service")
    ap.add_argument("--window", choices=["notfull", "full"], default="notfull")
    ap.add_argument("--base-url", default=None, help="外部已运行服务，如 http://127.0.0.1:13600")
    ap.add_argument("--data", default=None, help="SQLite 数据目录（默认临时目录）")
    ap.add_argument("--endpoint", default="/api/extracts/redrop",
                    help="HTTP 争抢端点（默认专用再落桶；可换 /api/extracts 验证通用写口）")
    args = ap.parse_args(argv)

    data_dir = Path(args.data) if args.data else Path(tempfile.mkdtemp(prefix="race_wc_gap_12-"))
    print(f"[race_wc_gap_12] mode={args.mode} window={args.window} data={data_dir}")
    if args.mode == "service":
        report = run_service(args.window, data_dir)
    else:
        report = run_http(args.base_url, args.window, data_dir, args.endpoint)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"[race_wc_gap_12] RACE_WC_GAP_12 verdict={report['verdict']} "
          f"new_rows={report['new_rows']} outcomes={report['outcomes']}")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""walk_sh_nannuo_04 · 照 SH-南糯-04 过五页验收。

顺序（页面巡检按工单五页）：摇蜜落桶 → 采蜜班次 → 巢脾抽检 → 水分折射 → 灌装批。
对一个已运行的蜡comb 服务（默认 http://127.0.0.1:13600）走真实 HTTP：
登录 dispatcher → 五页 HTML 200 且含本页文案 → 建 SH-南糯-04 主链 →
复现“刻度未满再落桶被拒、正式桶次零增、拒因上摇蜜条/灯红” →
补齐水分/掺假/灌装 → 摇蜜列表与间隔详情（上次离心时刻）对账。

退出码 0 = 全项通过；1 = 有失败项。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar

PAGES = [
    ("/extracts.html", "离心冷却刻度"),
    ("/harvests.html", "采蜜班次"),
    ("/combs.html", "巢脾抽检"),
    ("/moistures.html", "水分折射"),
    ("/fills.html", "灌装批"),
]

SHIFT = "SH-南糯-04"
HIVE = "HV-南糯-04"


class Walk:
    def __init__(self, base: str, user: str, pw: str):
        self.base = base.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self.user = user
        self.pw = pw
        self.results: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append((name, bool(ok), detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
        return bool(ok)

    def request(self, method: str, path: str, body=None, raw: bool = False):
        url = self.base + path
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.op.open(req, timeout=15) as r:
                text = r.read().decode("utf-8")
                if raw:
                    return r.status, text
                return r.status, json.loads(text or "{}")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", errors="replace")
            if raw:
                return e.code, text
            try:
                return e.code, json.loads(text or "{}")
            except json.JSONDecodeError:
                return e.code, {"error": text[:200]}

    def login(self) -> bool:
        st, body = self.request("POST", "/api/login", {"username": self.user, "password": self.pw})
        return self.check("登录 dispatcher", st == 200 and body.get("ok") is True, f"HTTP {st}")

    def walk_pages(self) -> None:
        for path, marker in PAGES:
            st, html = self.request("GET", path, raw=True)
            self.check(f"五页巡检 {path}", st == 200 and marker in html,
                       f"HTTP {st}，含「{marker}」={marker in html}")
        st, js = self.request("GET", "/static/js/pages/extracts.js", raw=True)
        self.check("摇蜜页脚本含再落桶接线", st == 200 and "/api/extracts/redrop" in js, f"HTTP {st}")

    def build_chain(self) -> None:
        st, b = self.request("POST", "/api/hives", {
            "hive_no": HIVE, "yard": "南糯坝", "frames": 24.0, "status": "正式", "note": "SH-南糯-04 南糯蜂场"})
        self.check("采蜜班次页·建蜂群 HV-南糯-04", st == 200 and (b.get("item") or {}).get("hive_no") == HIVE,
                   f"HTTP {st} {b.get('error', '')}")

        st, b = self.request("POST", "/api/harvests", {
            "shift_no": SHIFT, "hive_no": HIVE, "target_baum": 41.5,
            "status": "采蜜中", "note": "南糯蜂场离心计时 SH-南糯-04"})
        self.check("采蜜班次页·建班次 SH-南糯-04", st == 200 and (b.get("item") or {}).get("shift_no") == SHIFT,
                   f"HTTP {st} {b.get('error', '')}")

        st, b = self.request("POST", "/api/combs", {
            "sample_no": "CB-南糯-04", "shift_no": SHIFT, "cells_pct": 92.0,
            "status": "已抽", "note": "巢脾抽检高封盖已抽"})
        self.check("巢脾抽检页·登记已抽 CB-南糯-04", st == 200 and (b.get("item") or {}).get("status") == "已抽",
                   f"HTTP {st} {b.get('error', '')}")

    def extract_incident(self) -> None:
        q = urllib.parse.quote(SHIFT)
        st, c0 = self.request("GET", f"/api/extracts/cooling?shift_no={q}")
        self.check("摇蜜落桶页·首桶前刻度读数", st == 200 and c0.get("has_prior") is False
                   and c0.get("can_redrop") is True, f"HTTP {st} full={c0.get('full')}")

        st, b = self.request("POST", "/api/extracts/redrop", {
            "extract_no": "EX-南糯-04-1", "shift_no": SHIFT, "kg": 120.0,
            "note": "SH-南糯-04 首次离心落桶"})
        self.check("摇蜜落桶页·首桶正式落账", st == 200 and (b.get("item") or {}).get("status") == "已落桶",
                   f"HTTP {st} {b.get('error', '')}")

        st, c1 = self.request("GET", f"/api/extracts/cooling?shift_no={q}")
        self.check("读冷却刻度确认未满", st == 200 and c1.get("full") is False
                   and c1.get("last_extract_no") == "EX-南糯-04-1",
                   f"pct={c1.get('scale_pct')} elapsed={c1.get('elapsed_hours')}")

        st, rej = self.request("POST", "/api/extracts/redrop", {
            "extract_no": "EX-南糯-04-2", "shift_no": SHIFT, "kg": 118.5,
            "gap_hours": 24.0, "note": "刻度未满又被按下落桶键"})
        reason = rej.get("error", "")
        self.check("点再落桶被闸拒（400 + 冷却拒因）", st == 400 and rej.get("code") == "cooling_not_full"
                   and ("冷却" in reason and "72" in reason), f"HTTP {st} code={rej.get('code')} reason={reason}")

        st, lst = self.request("GET", "/api/extracts")
        sh_rows = [r for r in lst.get("items", []) if r.get("shift_no") == SHIFT]
        official = [r for r in sh_rows if r.get("status") == "已落桶"]
        nos = [r.get("extract_no") for r in official]
        self.check("验收·正式桶次零增且无 EX-南糯-04-2", nos == ["EX-南糯-04-1"],
                   f"正式桶行={nos}")

        st, snap = self.request("GET", f"/api/gate/snapshot?shift_no={q}")
        rd = snap.get("readiness") or {}
        ext = next((c for c in rd.get("checks", []) if c.get("code") == "extract"), {})
        self.check("齐套灯·未满涂红不假绿", rd.get("extract_lamp") == "red" and ext.get("ok") is False,
                   f"lamp={rd.get('extract_lamp')} ext_ok={ext.get('ok')} detail={ext.get('detail')}")

        st, tri = self.request("GET", "/api/gate/triage")
        hit = [i for i in tri.get("items", []) if i.get("ref") == SHIFT and i.get("kind") == "冷却未满"]
        self.check("阻断队列留冷却拒因（摇蜜条同源）", st == 200 and bool(hit),
                   hit[0]["text"] if hit else "triage 无 SH-南糯-04 冷却未满")

        # 摇蜜列表 vs 间隔详情：对上次离心时刻
        row1 = next((r for r in sh_rows if r.get("extract_no") == "EX-南糯-04-1"), {})
        self.check("摇蜜列表对间隔详情·上次离心时刻一致",
                   c1.get("last_drop_at") == row1.get("created_at") == (snap.get("cooling") or {}).get("last_drop_at"),
                   f"cooling={c1.get('last_drop_at')} list={row1.get('created_at')}")

        # 通用写口（页面原表单）同样被闸
        st, rej2 = self.request("POST", "/api/extracts", {
            "extract_no": "EX-南糯-04-FORM", "shift_no": SHIFT, "kg": 100.0,
            "gap_hours": 24.0, "status": "已落桶"})
        self.check("通用写口 POST /api/extracts 同闸", st == 400 and "冷却" in rej2.get("error", ""),
                   f"HTTP {st} {rej2.get('error', '')}")

    def downstream(self) -> None:
        st, b = self.request("POST", "/api/moistures", {
            "refract_no": "MR-南糯-04", "shift_no": SHIFT, "brix": 18.6,
            "status": "已测", "note": "水分折射 18.6 糖度可记档"})
        self.check("水分折射页·MR-南糯-04 已测", st == 200 and (b.get("item") or {}).get("status") == "已测",
                   f"HTTP {st} {b.get('error', '')}")

        st, b = self.request("POST", "/api/adulterations", {
            "screen_no": "AD-南糯-04", "shift_no": SHIFT, "flag": "无异常",
            "status": "已清", "note": "掺假筛查已清（灌装前置）"})
        self.check("掺假筛查·AD-南糯-04 已清", st == 200 and (b.get("item") or {}).get("status") == "已清",
                   f"HTTP {st} {b.get('error', '')}")

        st, b = self.request("POST", "/api/fills", {
            "fill_no": "FL-南糯-04", "shift_no": SHIFT, "liters": 520.0,
            "status": "已完成", "note": "南糯-04 灌装批"})
        self.check("灌装批页·FL-南糯-04 已完成", st == 200 and (b.get("item") or {}).get("fill_no") == "FL-南糯-04",
                   f"HTTP {st} {b.get('error', '')}")

        q = urllib.parse.quote(SHIFT)
        st, snap = self.request("GET", f"/api/gate/snapshot?shift_no={q}")
        fill_chk = next((c for c in (snap.get("readiness") or {}).get("checks", [])
                         if c.get("code") == "fill"), {})
        self.check("联读·灌装三项齐后灌装灯可继续", fill_chk.get("ok") is True, fill_chk.get("detail", ""))

        st, fills = self.request("GET", "/api/fills")
        self.check("灌装列表含 FL-南糯-04", any(r.get("fill_no") == "FL-南糯-04" for r in fills.get("items", [])),
                   f"HTTP {st}")

    def run(self) -> int:
        if not self.login():
            return 1
        self.walk_pages()
        self.build_chain()
        self.extract_incident()
        self.downstream()
        passed = sum(1 for _, ok, _ in self.results if ok)
        total = len(self.results)
        print(f"\n[walk_sh_nannuo_04] {passed}/{total} 项通过")
        return 0 if passed == total else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:13600")
    ap.add_argument("--username", default="dispatcher")
    ap.add_argument("--password", default="waxcomb")
    args = ap.parse_args()
    return Walk(args.base_url, args.username, args.password).run()


if __name__ == "__main__":
    sys.exit(main())

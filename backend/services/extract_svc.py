# -*- coding: utf-8 -*-
"""摇蜜落桶服务。

SH-南糯-04 闸（wc-f12 gap）：冷却刻度未满禁再离心落桶。
- 冷却刻度是只读读数：以桶册中上次“已落桶”的服务器时刻 created_at 为
  计时引用（policy.cooling_reading 纯规则），不新增影子账册、不搞双轨；
- 正式桶次只写 extract_batch 一本桶册；
- 落桶写口在 BEGIN IMMEDIATE 事务内先复校刻度再插入，同一班次的
  “检查 + 落桶”串行化，同窗双抢最多一路落账，绝不叠写双份。
"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso
from services.policy import MIN_EXTRACT_GAP_HOURS, cooling_reading
from services.wax_rules import readiness_from_snapshot  # noqa: F401  联读入口保留


class ExtractGateError(ValueError):
    """冷却/齐套闸拒绝落桶；code 为机器可读拒因码，gate 为判定快照。"""

    def __init__(self, message: str, code: str = "extract_gate_blocked", gate: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.gate = gate or {}


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM extract_batch ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM extract_batch WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def _require_fields(data: dict[str, Any], *, require_extract_no: bool) -> None:
    if require_extract_no and data.get("extract_no") in (None, ""):
        raise ValueError("extract_no不能为空")
    if data.get("shift_no") in (None, ""):
        raise ValueError("shift_no不能为空")
    if data.get("kg") in (None, ""):
        raise ValueError("kg不能为空")
    if data.get("gap_hours") in (None, ""):
        raise ValueError("gap_hours不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")


def _normalize_payload(payload: dict[str, Any], *, force_dropped: bool = False,
                       require_extract_no: bool = True) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '待摇')
    data.setdefault("note", '')
    data.setdefault("actor", 'system')
    data.setdefault("gap_hours", 0)
    if force_dropped:
        data["status"] = "已落桶"
    # 显式 redrop 动作标记（通用写口/HTTP 体也可带）一律按正式落桶过闸
    if str(data.get("action") or "") == "redrop" or data.get("redrop") is True:
        data["status"] = "已落桶"
    _require_fields(data, require_extract_no=require_extract_no)
    data["kg"] = float(data["kg"])
    data["gap_hours"] = float(data["gap_hours"])
    return data


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = _normalize_payload(payload, force_dropped=False, require_extract_no=True)
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or data.get("actor") or "system"

    # 正式落桶写口必须过冷却闸（含并发串行化）；待摇草稿等非落桶写入走原路径。
    if str(data.get("status")) == "已落桶":
        item, _verdict = _atomic_official_drop(data, actor)
        return item

    cols = ['extract_no', 'shift_no', 'kg', 'gap_hours', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO extract_batch (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("extract_batch", item_id, "create", "摇蜜落桶写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("extract_batch", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 待摇/其他状态回刷成“已落桶”同样过冷却闸，堵状态回刷旁路。
    if status == "已落桶" and str(old.get("status")) != "已落桶":
        verdict = evaluate_drop_gate(str(old.get("shift_no") or ""))
        if not verdict["ok"]:
            raise ExtractGateError(verdict["reason"], code=verdict["code"], gate=verdict)
    with connect() as conn:
        conn.execute(
            "UPDATE extract_batch SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    audit("extract_batch", item_id, "status", transition_note("extract_batch", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "摇蜜落桶", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "extract_svc.py",
        "title": "摇蜜落桶",
        "table": "extract_batch",
        "summary": summarize(),
        "note": "摇蜜落桶写口只服务本工序；冷却刻度读引用桶册上次已落桶时刻；下游可读须走 hive_gate 联读。",
    }


# ---------------------------------------------------------------------------
# SH-南糯-04 冷却刻度闸
# ---------------------------------------------------------------------------

def _latest_official_drop(conn, shift_no: str):
    return conn.execute(
        "SELECT * FROM extract_batch WHERE shift_no=? AND status='已落桶' ORDER BY id DESC LIMIT 1",
        (shift_no,),
    ).fetchone()


def _latest_comb(conn, shift_no: str):
    return conn.execute(
        "SELECT * FROM comb_sample WHERE shift_no=? ORDER BY id DESC LIMIT 1",
        (shift_no,),
    ).fetchone()


def cooling_for_shift(shift_no: str, *, now=None, conn=None) -> dict[str, Any]:
    """读某班次的摇蜜冷却刻度（只读派生读数，不写任何影子账）。

    拆开两件事：未满的“刻度”是派生读数；已落桶是桶册正式行。
    """
    own_conn = conn is None
    if own_conn:
        conn = connect()
    try:
        last = _latest_official_drop(conn, shift_no)
        comb = _latest_comb(conn, shift_no)
    finally:
        if own_conn:
            conn.close()
    last_d = dict(last) if last else None
    comb_d = dict(comb) if comb else None
    comb_status = (comb_d or {}).get("status")
    reading = cooling_reading(
        last_drop_at=(last_d or {}).get("created_at"),
        recorded_gap_hours=(last_d or {}).get("gap_hours"),
        now=now,
        required_hours=MIN_EXTRACT_GAP_HOURS,
    )
    cooling: dict[str, Any] = {
        "shift_no": shift_no,
        "comb_status": comb_status,
        "comb_ok": comb_status == "已抽",
        "last_extract_id": (last_d or {}).get("id"),
        "last_extract_no": (last_d or {}).get("extract_no"),
        "last_drop_at": (last_d or {}).get("created_at"),
        "last_gap_hours": (last_d or {}).get("gap_hours"),
        "official_bucket_count": None,
    }
    cooling.update(reading)
    cooling["can_redrop"] = bool(cooling["comb_ok"] and cooling["full"])
    return cooling


def evaluate_drop_gate(shift_no: str, *, now=None, conn=None) -> dict[str, Any]:
    """再落桶总判定：巢脾已抽 + 冷却刻度满格。拒绝时 reason 可直接上摇蜜条。"""
    cooling = cooling_for_shift(shift_no, now=now, conn=conn)
    comb_ok = bool(cooling["comb_ok"])
    scale_ok = bool(cooling["full"])
    checks = [
        {"code": "comb_drawn", "title": "巢脾已抽", "ok": comb_ok,
         "detail": "巢脾已抽，具备落桶前提" if comb_ok else "巢脾未抽禁摇蜜落桶"},
        {"code": "cooling_scale", "title": "冷却刻度满格", "ok": scale_ok,
         "detail": cooling["reason"]},
    ]
    # 工单场景里“已有上次落桶且刻度未满”是本闸主语，拒因优先给冷却刻度；
    # 首桶（无上次落桶、刻度免计）则由巢脾前提把关。
    if cooling["has_prior"] and not scale_ok:
        ok, code, reason = False, cooling.get("code") or "cooling_not_full", cooling["reason"]
    elif not comb_ok:
        ok, code, reason = False, "comb_not_drawn", "巢脾未抽禁摇蜜落桶"
    elif not scale_ok:
        ok, code, reason = False, cooling.get("code") or "cooling_not_full", cooling["reason"]
    else:
        ok, code, reason = True, "drop_gate_ok", "齐套：巢脾已抽且冷却刻度满格，可再离心落桶"
    return {"ok": ok, "code": code, "reason": reason, "shift_no": shift_no,
            "checks": checks, "cooling": cooling}


def _atomic_official_drop(data: dict[str, Any], actor: str, *, now=None) -> tuple[dict[str, Any], dict[str, Any]]:
    """在单个 IMMEDIATE 写事务内“复校刻度 + 插正式桶行”。

    两个摇蜜员同窗抢点时，后到者在锁释放后于事务内重读上次落桶时刻：
    未满则两路皆拒；满格双抢则仅一路落账，另一路看到新离心时刻后被拒，
    从根上杜绝桶次叠双份。
    """
    shift_no = str(data["shift_no"])
    conn = connect()
    verdict: dict[str, Any] | None = None
    item_id: int | None = None
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("BEGIN IMMEDIATE")
        verdict = evaluate_drop_gate(shift_no, now=now, conn=conn)
        if not verdict["ok"]:
            conn.rollback()
            raise ExtractGateError(verdict["reason"], code=verdict["code"], gate=verdict)

        cooling = verdict["cooling"]
        if cooling.get("has_prior") and cooling.get("elapsed_hours") is not None:
            # 以服务器计时尺回填本次间隔，保证计时尺与桶册同轨不对裂
            gap_value = round(float(cooling["elapsed_hours"]), 2)
        else:
            gap_value = float(data.get("gap_hours") or 0.0)

        extract_no = str(data.get("extract_no") or "").strip()
        if not extract_no:
            seq = conn.execute(
                "SELECT COUNT(*) AS c FROM extract_batch WHERE shift_no=?", (shift_no,)
            ).fetchone()["c"]
            extract_no = f"EX-{shift_no}-{int(seq) + 1:03d}"

        ts = now_iso()
        cols = ['extract_no', 'shift_no', 'kg', 'gap_hours', 'status', 'note', 'actor', 'created_at', 'updated_at']
        values = [
            extract_no, shift_no, float(data["kg"]), gap_value, "已落桶",
            data.get("note") or "", actor or data.get("actor") or "system", ts, ts,
        ]
        ph = ", ".join("?" for _ in cols)
        cur = conn.execute(
            "INSERT INTO extract_batch (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    except ExtractGateError:
        raise
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()

    audit("extract_batch", item_id, "create",
          f"摇蜜落桶写入（冷却闸放行，上次参照 { (verdict or {}).get('cooling', {}).get('last_extract_no') or '首桶'}）",
          actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item, verdict or {}


def redrop_bucket(payload: dict[str, Any], actor: str, *, now=None) -> dict[str, Any]:
    """离心席“再落桶”专用写口：读冷却刻度 -> 过闸 -> 原子落正式桶。

    返回 {"item": 正式桶行, "gate": 判定快照}；拒写抛 ExtractGateError。
    """
    data = _normalize_payload(payload, force_dropped=True, require_extract_no=False)
    data["actor"] = actor or data.get("actor") or "system"
    item, verdict = _atomic_official_drop(data, actor, now=now)
    return {"item": item, "gate": verdict}


def harvest_snapshot(shift_no: str) -> dict[str, Any]:
    with connect() as conn:
        shift = conn.execute("SELECT * FROM harvest_shift WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        hive = None
        if shift:
            hive = conn.execute("SELECT * FROM hive_registry WHERE hive_no=? ORDER BY id DESC LIMIT 1", (shift["hive_no"],)).fetchone()
        comb = conn.execute("SELECT * FROM comb_sample WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        extract = conn.execute("SELECT * FROM extract_batch WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        moisture = conn.execute("SELECT * FROM moisture_refract WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        adul = conn.execute("SELECT * FROM adulteration_screen WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        fill = conn.execute("SELECT * FROM fill_batch WHERE shift_no=? ORDER BY id DESC LIMIT 1", (shift_no,)).fetchone()
        label = None
        if fill:
            label = conn.execute("SELECT * FROM label_seal WHERE fill_no=? ORDER BY id DESC LIMIT 1", (fill["fill_no"],)).fetchone()
    return {
        "shift_no": shift_no,
        "hive": dict(hive) if hive else None,
        "shift": dict(shift) if shift else None,
        "comb": dict(comb) if comb else None,
        "extract": dict(extract) if extract else None,
        "moisture": dict(moisture) if moisture else None,
        "adulteration": dict(adul) if adul else None,
        "fill": dict(fill) if fill else None,
        "label": dict(label) if label else None,
    }


def wax_check_01() -> str:
    """蜂场值班核对 1：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对1 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_02() -> str:
    """蜂场值班核对 2：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对2 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_03() -> str:
    """蜂场值班核对 3：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对3 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_04() -> str:
    """蜂场值班核对 4：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对4 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_05() -> str:
    """蜂场值班核对 5：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对5 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_06() -> str:
    """蜂场值班核对 6：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对6 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_07() -> str:
    """蜂场值班核对 7：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对7 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_08() -> str:
    """蜂场值班核对 8：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对8 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_09() -> str:
    """蜂场值班核对 9：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对9 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_10() -> str:
    """蜂场值班核对 10：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对10 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_11() -> str:
    """蜂场值班核对 11：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对11 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_12() -> str:
    """蜂场值班核对 12：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对12 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_13() -> str:
    """蜂场值班核对 13：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对13 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_14() -> str:
    """蜂场值班核对 14：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对14 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_15() -> str:
    """蜂场值班核对 15：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对15 total=' + str(s['total']) + ' by=' + str(s['by_status'])

def wax_check_16() -> str:
    """蜂场值班核对 16：摇蜜落桶与邻工序对照。"""
    s = summarize()
    return '摇蜜落桶核对16 total=' + str(s['total']) + ' by=' + str(s['by_status'])


def wax_bundle() -> list[str]:
    return [fn() for fn in [wax_check_01, wax_check_02, wax_check_03, wax_check_04, wax_check_05, wax_check_06, wax_check_07, wax_check_08, wax_check_09, wax_check_10, wax_check_11, wax_check_12, wax_check_13, wax_check_14, wax_check_15, wax_check_16]]

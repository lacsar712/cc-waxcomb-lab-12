/* 蜂巢脾蜜检 · 摇蜜落桶（SH-南糯-04 冷却刻度闸） */
(function () {
  const api = "/api/extracts";
  const title = "摇蜜落桶";
  let lastCooling = null;

  async function refresh() {
    const rows = await WX.get(api);
    WX.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await WX.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  function renderCooling(c) {
    lastCooling = c || null;
    const lamp = document.getElementById("cool-lamp");
    const fill = document.getElementById("cool-scale-fill");
    const text = document.getElementById("cool-scale-text");
    const ref = document.getElementById("cool-ref");
    const shiftInput = document.getElementById("redrop-shift");
    const coolShift = document.getElementById("cool-shift");
    const shift = (c && c.shift_no) || (coolShift ? coolShift.value.trim() : "");
    if (shiftInput && shift) shiftInput.value = shift;
    if (!c) {
      if (lamp) { lamp.textContent = "未读刻度"; lamp.className = "chip"; }
      if (fill) fill.style.width = "0%";
      if (text) text.textContent = "尚未读取";
      if (ref) ref.textContent = "读刻度后显示上次离心时刻与参照桶号。";
      return;
    }
    const pct = Math.max(0, Math.min(100, Number(c.scale_pct || 0)));
    if (fill) {
      fill.style.width = pct.toFixed(1) + "%";
      fill.classList.toggle("full", !!c.full);
    }
    if (text) {
      const elapsed = c.elapsed_hours == null ? "—" : Number(c.elapsed_hours).toFixed(1);
      let tail;
      if (!c.has_prior) tail = "尚无上次落桶，首桶免冷却计时";
      else if (c.full) tail = "已满格，可再落桶";
      else tail = "还差 " + Number(c.remaining_hours || 0).toFixed(1) + "h，禁再落桶";
      text.textContent = "刻度 " + pct.toFixed(0) + "% · 距上次离心 " + elapsed + "h / 需 " +
        Number(c.required_hours || 72).toFixed(0) + "h · " + tail;
    }
    if (ref) {
      ref.textContent = c.has_prior
        ? "上次离心参照：" + (c.last_extract_no || "—") + " @ " + (c.last_drop_at || "—") +
          "；巢脾状态：" + (c.comb_status || "无抽检记录") + "（" + (c.comb_ok ? "已抽" : "未抽") + "）"
        : "尚无上次正式落桶；首桶免冷却计时，但仍须巢脾已抽。";
    }
    if (lamp) {
      if (c.can_redrop) {
        lamp.textContent = "绿灯 · 刻度满可再落";
        lamp.className = "chip ok";
      } else if (!c.comb_ok) {
        lamp.textContent = "红灯 · 巢脾未抽";
        lamp.className = "chip warn";
      } else {
        lamp.textContent = "红灯 · 冷却未满禁落";
        lamp.className = "chip warn";
      }
    }
  }

  async function readCooling(shift) {
    const coolShift = document.getElementById("cool-shift");
    const s = (shift || (coolShift ? coolShift.value.trim() : "")).trim();
    if (!s) { WX.flash("请填写班次号后再读冷却刻度", true); return null; }
    const c = await WX.get("/api/extracts/cooling?shift_no=" + encodeURIComponent(s));
    renderCooling(c);
    return c;
  }

  function bind() {
    WX.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WX.flash(e, true));

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await WX.post(api, body);
        WX.flash(title + "已写入", false);
        e.target.reset();
        if (body.status === "已落桶" && body.shift_no) {
          document.getElementById("cool-shift").value = body.shift_no;
          await readCooling(body.shift_no).catch(() => {});
        }
        await refresh();
      } catch (ex) {
        WX.flash(ex, true); // 闸拒因留在摇蜜条
        try {
          const s = (new FormData(e.target).get("shift_no") || "").toString();
          if (s) await readCooling(s);
        } catch (_) {}
      }
    };

    const coolBtn = document.getElementById("btn-cool-read");
    if (coolBtn) coolBtn.onclick = () => readCooling().catch((e) => WX.flash(e, true));

    const redropForm = document.getElementById("redrop-form");
    if (redropForm) {
      redropForm.onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        const coolShift = document.getElementById("cool-shift");
        if (!body.shift_no) body.shift_no = coolShift ? coolShift.value.trim() : "";
        if (body.kg === "" || body.kg == null) { WX.flash("净重kg不能为空", true); return; }
        try {
          const res = await WX.post("/api/extracts/redrop", body);
          const item = (res && res.item) || {};
          WX.flash("再落桶已记：" + (item.extract_no || "") +
            "（正式桶次 +1），冷却刻度以新离心时刻重新起算", false);
          e.target.reset();
          document.getElementById("redrop-shift").value = body.shift_no;
          await refresh();
          await readCooling(body.shift_no);
        } catch (ex) {
          WX.flash(ex, true); // 拒因留摇蜜条：冷却未满 / 巢脾未抽
          try { await readCooling(body.shift_no); } catch (_) {}
        }
      };
    }

    document.getElementById("btn-cross").onclick = async () => {
      try {
        const shift = document.getElementById("cross-shift").value.trim();
        const out = await WX.get("/api/gate/snapshot?shift_no=" + encodeURIComponent(shift));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        const readyBox = document.getElementById("readiness-box");
        if (readyBox) WX.renderReadiness(readyBox, out.readiness);
        if (out.cooling) renderCooling(out.cooling);
      } catch (ex) {
        WX.flash(ex, true);
      }
    };
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await WX.boot(title);
        await refresh();
        const pre = document.getElementById("cool-shift");
        if (pre && pre.value.trim()) {
          try { await readCooling(pre.value.trim()); } catch (e) { WX.flash(e, true); }
        }
      } catch (e) {
        WX.flash(e, true);
      }
    }, 50);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();

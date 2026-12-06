"""gd_f05 · 失败测乙 —— 测厚联检页的空读显示与影子待测/原子升正。

任务书口径（乙写法的页面侧 + 一条正确性口径）：
  空读挂在影子待测条上，仪读有效才原子升正进测厚册；
  测厚联检页不得把空读显示成“已测得”；壁厚栏在仪读为空时必须空着，
  邻支的 1.2 mm 不能借过来。只在页面标待测、库里仍留估算值，
  出窑放行仍会读到假毫米 —— 所以本文件同时校验出窑合格对该毫米的引用。
"""
from __future__ import annotations

import json
import shutil

import pytest

from gd_f05_support import NEIGHBOR_MM, render_gauges_page


def _table_for_sample(rendered: dict, sample: str):
    for table in rendered.get("tables", []):
        headers = table.get("headers", [])
        for row in table.get("rows", []):
            cells = row.get("cells", [])
            if cells and cells[0] == sample:
                return table, headers, row
    return None, None, None


def _col(headers: list[str], *names: str) -> int:
    for i, h in enumerate(headers):
        for n in names:
            if n in h:
                return i
    return -1


def test_yi_01_wall_api_canonical_read_model_marks_blank_not_measured(gd_client, gd_tokens):
    r = gd_client.get("/api/v1/gauges/wall", headers={"Authorization": f"Bearer {gd_tokens['qc']}"})
    assert r.status_code == 200, r.text
    data = r.json()
    items = data["items"]

    g05 = next(x for x in items if x["sample_tube_no"] == "G-05")
    assert g05["gauge_reading_ok"] == 0
    # 规范读模型：空读行 measured=False、wall_mm=None（原始列里的 1.2 是事故残留，不得作为测得值外发）
    assert g05.get("measured") is False, g05
    assert g05.get("wall_mm") is None, g05
    assert "待测" in g05.get("status_label", ""), g05

    st4401 = next(x for x in items if x["sample_tube_no"] == "ST-4401")
    assert st4401.get("measured") is True
    assert float(st4401["wall_mm"]) == 1.42

    # 响应必须带影子待测条列表（乙：空读挂待测条，而不是塞进壁厚册）
    assert isinstance(data.get("pending"), list)


def test_yi_02_page_renders_g05_blank_as_pending_without_1_2(gd_client, gd_tokens, tmp_path):
    if not shutil.which("node"):
        pytest.skip("环境无 node，跳过真实页面渲染")
    headers = {"Authorization": f"Bearer {gd_tokens['qc']}"}
    wall = gd_client.get("/api/v1/gauges/wall", headers=headers).json()
    summary = gd_client.get("/api/v1/gauges/summary", headers=headers).json()
    chron = gd_client.get("/api/v1/gauges/chronicle", headers=headers)
    chronicle = chron.json().get("items", []) if chron.status_code == 200 else []

    payload_path = tmp_path / "page_payload.json"
    payload_path.write_text(
        json.dumps(
            {
                "rows": wall["items"],
                "pending": wall.get("pending", []),
                "summary": summary,
                "chronicle": chronicle,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    import subprocess

    from gd_f05_support import UI_HARNESS

    proc = subprocess.run(
        ["node", str(UI_HARNESS), str(payload_path)],
        cwd=str(UI_HARNESS.parent.parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    rendered = json.loads(proc.stdout.strip().splitlines()[-1])

    table, hdrs, row = _table_for_sample(rendered, "G-05")
    assert table is not None, f"页面表格中找不到 G-05 行；渲染表: {rendered['tables']}"
    mm_idx = _col(hdrs, "壁厚", "厚度", "mm")
    status_idx = _col(hdrs, "状态")
    assert mm_idx >= 0 and status_idx >= 0, hdrs

    mm_cell = row["cells"][mm_idx]
    status_cell = row["cells"][status_idx]
    # 核心断言：空读行的壁厚单元格必须空/待测，绝不能出现借来的 1.2
    assert str(NEIGHBOR_MM) not in mm_cell, f"G-05 壁厚格显示了估算值: {mm_cell!r}"
    assert mm_cell.strip() in ("—", "-", "", "待测", "空读待测", "待测（空读）") or "待测" in mm_cell
    assert "合格" not in status_cell and "已测" not in status_cell, (mm_cell, status_cell)

    # 有效实测行照常显示真实毫米与合格状态
    _, _, ok_row = _table_for_sample(rendered, "ST-4401")
    assert ok_row is not None
    assert "1.42" in ok_row["cells"][mm_idx]
    assert "合格" in ok_row["cells"][status_idx]

    # 页面必须有影子待测条区块（乙写法的落点）
    assert rendered.get("has_pending_section") is True, rendered["pageText"][:500]


def test_yi_03_gauges_view_source_guards_blank_mm():
    """静态兜底：页面源码里壁厚格必须按 measured 口径渲染，而不是直接打印 measured_mm。"""
    from gd_f05_support import ROOT

    src_text = (ROOT / "frontend" / "js" / "views" / "gauges.js").read_text(encoding="utf-8")
    compact = src_text.replace(" ", "").replace("\n", "")
    assert "pending" in compact  # 影子待测条
    # 壁厚格必须有 measured 口径闸门；旧的裸打印 measured_mm 三元不得残留
    assert ("r.measured" in compact or "row.measured" in compact or "isMeasured" in compact)
    assert "measured_mm!=null?r.measured_mm" not in compact


def test_yi_04_blank_goes_to_shadow_pending_then_valid_read_atomically_promotes(gd_db):
    from backend.gauges import service as gauge_svc

    # 第一次：仪读为空且没有数字 → 挂影子待测条（值为空，绝不含估算毫米）
    pending_res = gauge_svc.record_gauge_reading(
        sample_tube_no="G-09",
        kiln_slot_code="K-A01",
        measured_mm=None,
        gauge_ok=False,
        inspector_id=2,
        actor_name="qc02",
    )
    assert pending_res["ok"] is True, pending_res
    assert pending_res.get("state") == "pending", pending_res

    import sqlite3

    conn = sqlite3.connect(gd_db)
    conn.row_factory = sqlite3.Row
    try:
        strips = [dict(r) for r in conn.execute("SELECT * FROM gauge_pending WHERE sample_tube_no='G-09'")]
        official_before = [
            dict(r) for r in conn.execute("SELECT * FROM wall_gauges WHERE sample_tube_no='G-09'")
        ]
        events_blank = [
            dict(r) for r in conn.execute(
                "SELECT event_type, measured_mm FROM gauge_chronicle WHERE sample_tube_no='G-09'"
            )
        ]
    finally:
        conn.close()
    assert len(strips) == 1
    assert strips[0]["reporter_id"] == 2
    assert official_before == []  # 空读不进测厚册
    assert any(e["event_type"] == "blank_pending" for e in events_blank)

    # 第二次：仪读有效（真实读数 1.28）→ 同一事务原子升正进测厚册并撤掉影子条
    promo = gauge_svc.record_gauge_reading(
        sample_tube_no="G-09",
        kiln_slot_code="K-A01",
        measured_mm=1.28,
        gauge_ok=True,
        inspector_id=2,
        actor_name="qc02",
    )
    assert promo["ok"] is True, promo
    assert promo.get("promoted") is True, promo

    conn = sqlite3.connect(gd_db)
    conn.row_factory = sqlite3.Row
    try:
        official = [dict(r) for r in conn.execute("SELECT * FROM wall_gauges WHERE sample_tube_no='G-09'")]
        strips_after = [dict(r) for r in conn.execute("SELECT * FROM gauge_pending WHERE sample_tube_no='G-09'")]
        events = [
            dict(r)
            for r in conn.execute(
                "SELECT event_type, measured_mm, actor_id FROM gauge_chronicle WHERE sample_tube_no='G-09' ORDER BY id"
            )
        ]
    finally:
        conn.close()
    assert len(official) == 1
    assert float(official[0]["measured_mm"]) == 1.28 and official[0]["gauge_reading_ok"] == 1
    assert strips_after == []  # 影子条已原子升正撤销，不存在“既进册又留影子”
    assert [e["event_type"] for e in events] == ["blank_pending", "measured"]
    assert events[-1]["measured_mm"] == 1.28 and events[-1]["actor_id"] == 2


def test_yi_05_shipping_page_data_references_wall_mm_and_blocks_fake(gd_client, gd_tokens, gd_db):
    """五页顺序第 2 页：出窑合格必须引用该毫米，且不能把 G-05 的 1.2 当合格壁厚放行。"""
    r = gd_client.get("/api/v1/shipping/lots", headers={"Authorization": f"Bearer {gd_tokens['op']}"})
    assert r.status_code == 200, r.text
    lots = r.json()["items"]
    lot1 = next(x for x in lots if x["lot_code"] == "LOT-20260403-0001")
    ref = lot1.get("wall_ref")
    assert ref is not None, "出窑批次数据必须携带对测厚毫米的引用 wall_ref"
    # K-A01 上存在 G-05 空读+1.2 假值：引用状态必须是拦截/无效，不得给出可放行的实测毫米
    assert ref.get("status") in ("blocked_estimate", "invalid_blank_estimate"), ref
    assert ref.get("usable_mm") is None
    assert any(g.get("sample_tube_no") == "G-05" for g in ref.get("flagged", []))

    # 把该批次弄成“除壁厚外都可盖章”（应力已检、样已回），盖章仍必须被假毫米拦下。
    # 应力登记走另一切口（合格章未盖前应力栏禁预填），这里直接置位联检状态以聚焦壁厚口径。
    lot_id = lot1["id"]
    import sqlite3

    conn = sqlite3.connect(gd_db)
    try:
        conn.execute("UPDATE wall_gauges SET sample_returned = 1")
        conn.execute("UPDATE ship_lots SET stress_checked = 1 WHERE id = ?", (lot_id,))
        conn.commit()
    finally:
        conn.close()

    sr = gd_client.post(
        f"/api/v1/shipping/lots/{lot_id}/stamp",
        headers={"Authorization": f"Bearer {gd_tokens['op']}"},
        json={"stress_mpa": 70.0},
    )
    assert sr.status_code == 400, sr.text
    assert "空读" in sr.text or "估算" in sr.text or "壁厚" in sr.text, sr.text

    lots2 = gd_client.get("/api/v1/shipping/lots", headers={"Authorization": f"Bearer {gd_tokens['op']}"}).json()["items"]
    lot1b = next(x for x in lots2 if x["id"] == lot_id)
    assert lot1b["stamp_applied"] == 0 and lot1b["ship_status"] == "in_kiln"


def test_yi_06_shipping_page_renders_wall_mm_reference_and_block(gd_client, gd_tokens, tmp_path):
    """五页顺序第 2 页的页面侧：出窑合格表必须出现壁厚引用列，并把 G-05 假毫米显示为拦截。"""
    if not shutil.which("node"):
        pytest.skip("环境无 node，跳过真实页面渲染")
    r = gd_client.get("/api/v1/shipping/lots", headers={"Authorization": f"Bearer {gd_tokens['op']}"})
    assert r.status_code == 200, r.text
    lots = r.json()["items"]

    payload_path = tmp_path / "shipping_page.json"
    payload_path.write_text(json.dumps({"lots": lots}, ensure_ascii=False), encoding="utf-8")

    import subprocess

    from gd_f05_support import UI_HARNESS

    proc = subprocess.run(
        ["node", str(UI_HARNESS), str(payload_path), "shipping"],
        cwd=str(UI_HARNESS.parent.parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    rendered = json.loads(proc.stdout.strip().splitlines()[-1])

    table, hdrs, row = _table_for_sample(rendered, "LOT-20260403-0001")
    assert table is not None, f"出窑页找不到批次行: {rendered['tables']}"
    mm_idx = _col(hdrs, "壁厚", "厚度", "测厚")
    assert mm_idx >= 0, f"出窑合格页缺少壁厚引用列，表头={hdrs}"
    cell = row["cells"][mm_idx]
    assert "G-05" in cell, cell
    assert ("拦截" in cell or "空读" in cell or "待测" in cell), cell
    # 不得把 1.2 当作可放行的实测合格毫米（允许作为“被拦截的估算值”留痕展示）
    assert not ("1.2" in cell and "拦截" not in cell and "估算" not in cell), cell
    assert rendered.get("has_wall_reference") is True

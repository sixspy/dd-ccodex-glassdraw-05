"""gd_f05 · 失败测甲 —— 测厚联检服务的空读仪读判定。

任务书口径（甲写法）：
  空读到来时，壁厚数字只能经同一数据库事务拒绝写入；估算值碰上来就回滚，
  正式壁厚零改。空读就是没有读数，目测与邻支的 1.2 mm 都不能顶上。

本文件在修复前应当全部/部分为红（当前种子只有一个 Python 前置 return，
没有事务边界、没有编年留痕、没有完成数口径，且复现夹具 G-05 的 1.2 会被读模型采信）。
"""
from __future__ import annotations

import sqlite3

import pytest

from gd_f05_support import NEIGHBOR_MM, q


def _raw_g05(db_path: str) -> list[dict]:
    conn = sqlite3.connect(db_path)
    try:
        return q(
            conn,
            "SELECT id, sample_tube_no, measured_mm, gauge_reading_ok, remark"
            " FROM wall_gauges WHERE sample_tube_no = 'G-05' ORDER BY id",
        )
    finally:
        conn.close()


def _chronicle(db_path: str, event_type: str | None = None) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if event_type:
            rows = conn.execute(
                "SELECT * FROM gauge_chronicle WHERE sample_tube_no='G-05' AND event_type=?"
                " ORDER BY id",
                (event_type,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM gauge_chronicle WHERE sample_tube_no='G-05' ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        pytest.fail("缺少 gauge_chronicle 编年审计表：毫米留痕无处可写")
    finally:
        conn.close()


def test_jia_01_fixture_shape(gd_db):
    rows = _raw_g05(gd_db)
    assert len(rows) == 1
    g05 = rows[0]
    assert g05["sample_tube_no"] == "G-05"
    assert g05["gauge_reading_ok"] == 0          # 仪读状态为空
    assert float(g05["measured_mm"]) == NEIGHBOR_MM  # 壁厚栏却是 1.2


def test_jia_02_service_rejects_estimate_in_transaction_and_keeps_ledger_untouched(gd_db):
    from backend.gauges import service as gauge_svc

    before = _raw_g05(gd_db)
    before_ids = [r["id"] for r in before]

    result = gauge_svc.record_gauge_reading(
        sample_tube_no="G-05",
        kiln_slot_code="K-A01",
        measured_mm=NEIGHBOR_MM,  # 化验员想按上一支管子填的 1.2
        gauge_ok=False,           # 测厚仪屏幕空白：空读
        inspector_id=2,           # 身份鉴权服务解析出的录入人（质检乙班 qc02）
        actor_name="qc02",
    )

    assert result.get("ok") is False, result
    detail = str(result.get("reason") or result.get("message") or result)
    assert ("空读" in detail and ("估算" in detail or "顶替" in detail)) or "估算壁厚" in detail, detail

    after = _raw_g05(gd_db)
    # 同一事务拒绝写入并回滚：正式壁厚册 G-05 仍只有复现夹具那一行、数值原样、id 不变
    assert [r["id"] for r in after] == before_ids
    assert len(after) == 1
    assert float(after[0]["measured_mm"]) == NEIGHBOR_MM
    assert after[0]["gauge_reading_ok"] == 0

    # 估算数字不得借道影子待测条存一份
    conn = sqlite3.connect(gd_db)
    try:
        try:
            pending = q(conn, "SELECT * FROM gauge_pending WHERE sample_tube_no='G-05'")
        except sqlite3.OperationalError:
            pending = []
        assert pending == [] or all(p.get("measured_mm") is None for p in pending)
    finally:
        conn.close()

    # 编年审计：这次估算撞闸必须留下毫米留痕（拒绝事件，带 1.2 与录入人）
    rejected = _chronicle(gd_db, "estimate_rejected")
    assert rejected, "编年里必须有一条空读估算拒绝留痕"
    assert any(
        abs(float(e["measured_mm"]) - NEIGHBOR_MM) < 1e-9 and e.get("actor_id") == 2
        for e in rejected
    ), rejected

    # 编年里绝不能出现 G-05 的“测定完成”
    measured = _chronicle(gd_db, "measured")
    assert measured == [], f"空读估算不得写成测定完成: {measured}"


def test_jia_03_http_endpoint_returns_400_and_writes_nothing(gd_client, gd_tokens, gd_db):
    from gd_f05_support import auth_header

    r = gd_client.post(
        "/api/v1/gauges/wall",
        headers=auth_header(gd_tokens["qc"]),
        json={
            "sample_tube_no": "G-05",
            "kiln_slot_code": "K-A01",
            "measured_mm": NEIGHBOR_MM,
            "gauge_reading_ok": False,
        },
    )
    assert r.status_code == 400, r.text
    assert "空读" in r.text or "估算" in r.text

    rows = _raw_g05(gd_db)
    assert len(rows) == 1  # 双请求/单请求都不得新增正式壁厚行


def test_jia_04_summary_completion_count_and_avg_exclude_fake_mm(gd_db):
    from backend.gauges import service as gauge_svc

    summary = gauge_svc.joint_inspection_summary()
    # 种子里仅 ST-4401（1.42，仪读有效）算正式联检完成；
    # G-05（空读+1.2 估算）与 ST-4408（空读无值）都不得计入完成数。
    assert summary.get("completed_count") == 1, summary
    assert summary["bad_reads"] == 2, summary
    assert summary["pending_samples"] == 2, summary
    # 均值壁厚只认有效实测，假 1.2 不得污染（旧口径会算成 1.31）
    assert summary.get("avg_wall_mm") == 1.42, summary


def test_jia_05_reconcile_quarantines_existing_blank_estimate_with_audit(gd_db):
    """存量事故夹具 G-05 的假毫米要能被事务化隔离并在编年留痕，而不是只改页面标签。"""
    from backend.gauges import service as gauge_svc

    result = gauge_svc.reconcile_blank_estimates()
    assert result.get("ok") is True, result
    assert int(result.get("quarantined", 0)) >= 1, result

    rows = _raw_g05(gd_db)
    assert len(rows) == 1
    assert rows[0]["measured_mm"] is None  # 假毫米从正式壁厚列摘除
    assert rows[0]["gauge_reading_ok"] == 0

    events = _chronicle(gd_db, "quarantined")
    assert events and any(abs(float(e["measured_mm"]) - NEIGHBOR_MM) < 1e-9 for e in events), events

    summary = gauge_svc.joint_inspection_summary()
    assert summary["completed_count"] == 1
    assert summary["avg_wall_mm"] == 1.42


def test_jia_06_valid_read_still_records_measured_with_actor_trace(gd_db):
    """对照：仪读真正有效时，1.42 一类实测必须正常落册并写“测定完成”编年。"""
    from backend.gauges import service as gauge_svc

    result = gauge_svc.record_gauge_reading(
        sample_tube_no="G-10",
        kiln_slot_code="K-A01",
        measured_mm=1.42,
        gauge_ok=True,
        inspector_id=2,
        actor_name="qc02",
    )
    assert result["ok"] is True, result
    row = result["gauge"]
    assert float(row["measured_mm"]) == 1.42 and row["gauge_reading_ok"] == 1

    conn = sqlite3.connect(gd_db)
    conn.row_factory = sqlite3.Row
    try:
        ev = [dict(r) for r in conn.execute(
            "SELECT * FROM gauge_chronicle WHERE sample_tube_no='G-10' AND event_type='measured'"
        ).fetchall()]
    finally:
        conn.close()
    assert len(ev) == 1
    assert ev[0]["actor_id"] == 2 and ev[0]["actor_name"] == "qc02"


def test_jia_07_dashboard_completion_count_is_wired_to_real_metric():
    """第三处假绿：总览看板的“联检完成数”必须接 completed_count（只数有效实测）。"""
    from gd_f05_support import ROOT

    dashboard_src = (ROOT / "frontend" / "js" / "views" / "dashboard.js").read_text(encoding="utf-8")
    assert "completed_count" in dashboard_src
    # 看板测厚联检分组必须出现“联检完成”这一指标行
    assert "联检完成" in dashboard_src

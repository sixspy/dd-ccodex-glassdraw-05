from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection
from backend.stubs.registry import run_cut_checks

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def list_lots(status: str | None = None) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        sql = """
        SELECT l.*, s.slot_code, r.run_code
        FROM ship_lots l
        LEFT JOIN kiln_slots s ON s.id = l.slot_id
        LEFT JOIN furnace_runs r ON r.id = l.run_id
        """
        if status:
            rows = fetch_all(conn, sql + " WHERE l.ship_status = ? ORDER BY l.id DESC", (status,))
        else:
            rows = fetch_all(conn, sql + " ORDER BY l.id DESC LIMIT 200")
        for lot in rows:
            lot["wall_ref"] = wall_reference_for_slot(conn, lot.get("slot_code"))
        return rows
    finally:
        conn.close()


def wall_reference_for_slot(conn, slot_code: str | None) -> dict[str, Any]:
    """出窑合格服务对测厚毫米的引用口径（gd_f05）。

    只承认 gauge_reading_ok=1 且 measured_mm 非空的实测毫米；
    同一窑位若存在“空读却带毫米”的事故行（如 G-05 的 1.2），
    引用状态为 blocked_estimate —— 出窑放行不得读取该假毫米。
    """
    empty = {
        "status": "unknown",
        "usable_mm": None,
        "latest_mm": None,
        "flagged": [],
        "measured": [],
    }
    if not slot_code:
        return empty
    rows = fetch_all(
        conn,
        "SELECT * FROM wall_gauges WHERE kiln_slot_code = ? ORDER BY id DESC",
        (slot_code,),
    )
    flagged = [
        {
            "sample_tube_no": r["sample_tube_no"],
            "measured_mm": r["measured_mm"],
            "gauge_id": r["id"],
            "gauge_reading_ok": r["gauge_reading_ok"],
        }
        for r in rows
        if not r.get("gauge_reading_ok") and r.get("measured_mm") is not None
    ]
    measured = [
        {
            "sample_tube_no": r["sample_tube_no"],
            "measured_mm": r["measured_mm"],
            "gauge_id": r["id"],
        }
        for r in rows
        if r.get("gauge_reading_ok") and r.get("measured_mm") is not None
    ]
    if flagged:
        return {
            "status": "blocked_estimate",
            "usable_mm": None,  # 假毫米绝不可作为放行壁厚
            "latest_mm": float(measured[0]["measured_mm"]) if measured else None,
            "flagged": flagged,
            "measured": measured[:5],
        }
    if not measured:
        return {
            "status": "pending",
            "usable_mm": None,
            "latest_mm": None,
            "flagged": [],
            "measured": [],
        }
    latest = measured[0]
    return {
        "status": "measured",
        "usable_mm": float(latest["measured_mm"]),
        "latest_mm": float(latest["measured_mm"]),
        "flagged": [],
        "measured": measured[:5],
    }


def list_slots() -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        return fetch_all(conn, "SELECT * FROM kiln_slots ORDER BY slot_code")
    finally:
        conn.close()


def occupy_slot(slot_id: int, delta: int) -> dict[str, Any]:
    conn = get_connection()
    try:
        row = fetch_one(conn, "SELECT * FROM kiln_slots WHERE id = ?", (slot_id,))
        if not row:
            return {"ok": False, "reason": "窑位不存在"}
        new_count = int(row["occupied_count"]) + delta
        if new_count < 0 or new_count > int(row["capacity_tubes"]):
            return {"ok": False, "reason": "占用超出容量"}
        conn.execute("UPDATE kiln_slots SET occupied_count = ? WHERE id = ?", (new_count, slot_id))
        conn.commit()
        return {"ok": True, "occupied_count": new_count}
    finally:
        conn.close()


def create_ship_lot(payload: dict[str, Any]) -> dict[str, Any]:
    conn = get_connection()
    try:
        code = payload.get("lot_code") or _next_lot_code(conn)
        conn.execute(
            "INSERT INTO ship_lots (lot_code, run_id, slot_id, in_tube_count, out_tube_count,"
            " stress_checked, stamp_applied, trial_batch, retail_tag, ship_status, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                code,
                payload.get("run_id"),
                payload.get("slot_id"),
                int(payload["in_tube_count"]),
                payload.get("out_tube_count"),
                0,
                0,
                int(payload.get("trial_batch", 0)),
                payload.get("retail_tag", "hold"),
                "in_kiln",
                _utc_now(),
            ),
        )
        conn.commit()
        return {"ok": True, "lot": fetch_one(conn, "SELECT * FROM ship_lots WHERE lot_code = ?", (code,))}
    finally:
        conn.close()


def align_out_count(lot_id: int, out_count: int) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    ctx = {"count_mismatch": 1 if int(lot["in_tube_count"]) != out_count else 0}
    cuts = run_cut_checks("ship_lot", {**ctx, "wrong_ship_flag": lot.get("wrong_ship_flag", 0)})
    if any(c.get("block") for c in cuts if c.get("cut") == "入窑支数与出窑支数须同笔对齐"):
        return {"ok": False, "reason": "入窑支数与出窑支数须同笔对齐", "cuts": cuts}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET out_tube_count = ?, updated_at = ? WHERE id = ?",
            (out_count, _utc_now(), lot_id),
        )
        conn.commit()
        return {"ok": True, "lot": _get_lot(lot_id)}
    finally:
        conn.close()


def apply_pass_stamp(lot_id: int, stress_mpa: float, stamper_id: int) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    conn = get_connection()
    try:
        # gd_f05：出窑合格必须引用测厚毫米；窑位上存在空读估算假值时严禁按 1.2 放行
        slot_row = fetch_one(conn, "SELECT slot_code FROM kiln_slots WHERE id = ?", (lot.get("slot_id"),))
        wall_ref = wall_reference_for_slot(conn, slot_row["slot_code"] if slot_row else None)
        if wall_ref["status"] == "blocked_estimate":
            flagged_text = "、".join(
                f"{f['sample_tube_no']} 的 {f['measured_mm']}mm（空读估算）"
                for f in wall_ref["flagged"]
            )
            return {
                "ok": False,
                "reason": f"测厚仪空读禁用估算壁厚顶替：{flagged_text} 不得作为出窑合格壁厚，"
                          "请先完成有效仪读升正或隔离估算值",
                "wall_ref": wall_ref,
            }

        gauge_pending = fetch_one(
            conn,
            "SELECT COUNT(*) AS c FROM wall_gauges WHERE sample_returned = 0",
        )
        ctx = {
            "sample_returned": 0 if gauge_pending and gauge_pending["c"] else 1,
            "stress_checked": lot.get("stress_checked", 0),
            "stamp_applied": lot.get("stamp_applied", 0),
        }
        cuts = run_cut_checks("ship_stamp", ctx)
        blocking = [c for c in cuts if c.get("block")]
        if blocking:
            return {"ok": False, "cuts": blocking}
        if not lot.get("stress_checked"):
            return {"ok": False, "reason": "出窑缺应力快测联检"}
        conn.execute(
            "INSERT INTO stress_stamps (lot_id, stress_mpa, prefill_blocked, stamped_at, stamper_id)"
            " VALUES (?,?,?,?,?)",
            (lot_id, stress_mpa, 0, _utc_now(), stamper_id),
        )
        conn.execute(
            "UPDATE ship_lots SET stamp_applied = 1, ship_status = 'stamped', updated_at = ? WHERE id = ?",
            (_utc_now(), lot_id),
        )
        conn.commit()
        return {"ok": True, "wall_ref": wall_ref}
    finally:
        conn.close()


def record_stress_check(lot_id: int, stress_mpa: float) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    if not lot.get("stamp_applied") and stress_mpa > 0:
        cuts = run_cut_checks("ship_stamp", {"stamp_applied": 0})
        if any(c.get("block") for c in cuts):
            return {"ok": False, "reason": "合格章未盖前应力栏禁预填"}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET stress_checked = 1, updated_at = ? WHERE id = ?",
            (_utc_now(), lot_id),
        )
        existing = fetch_one(conn, "SELECT id FROM stress_stamps WHERE lot_id = ?", (lot_id,))
        if existing:
            conn.execute(
                "UPDATE stress_stamps SET stress_mpa = ?, prefill_blocked = ? WHERE lot_id = ?",
                (stress_mpa, 0 if lot.get("stamp_applied") else 1, lot_id),
            )
        else:
            conn.execute(
                "INSERT INTO stress_stamps (lot_id, stress_mpa, prefill_blocked, stamped_at)"
                " VALUES (?,?,?,?)",
                (lot_id, stress_mpa, 0 if lot.get("stamp_applied") else 1, _utc_now()),
            )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def wrong_ship_disposition(lot_id: int, mode: str) -> dict[str, Any]:
    if mode not in ("return_truck", "shadow_hold"):
        return {"ok": False, "reason": "须整车退回或影子扣留择一"}
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET wrong_ship_flag = 1, disposition = ?, ship_status = ?, updated_at = ?"
            " WHERE id = ?",
            (mode, "returned" if mode == "return_truck" else "shadow", _utc_now(), lot_id),
        )
        if mode == "shadow_hold":
            conn.execute(
                "INSERT INTO shadow_holds (lot_id, hold_reason, qty_tubes, active, created_at)"
                " VALUES (?,?,?,?,?)",
                (lot_id, "错发管影子扣留", lot.get("out_tube_count") or lot["in_tube_count"], 1, _utc_now()),
            )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def set_retail_tag(lot_id: int, tag: str) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    trial = int(lot.get("trial_batch", 0))
    if trial and tag == "retail":
        cuts = run_cut_checks("ship_lot", {"trial_retail_mismatch": 1})
        if any(c.get("block") for c in cuts):
            return {"ok": False, "reason": "试拉批次被库页标成量产可售"}
    conn = get_connection()
    try:
        conn.execute("UPDATE ship_lots SET retail_tag = ?, updated_at = ? WHERE id = ?", (tag, _utc_now(), lot_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def shipping_dashboard() -> dict[str, Any]:
    conn = get_connection()
    try:
        stamped = fetch_one(conn, "SELECT COUNT(*) AS c FROM ship_lots WHERE stamp_applied = 1")
        in_kiln = fetch_one(conn, "SELECT COUNT(*) AS c FROM ship_lots WHERE ship_status = 'in_kiln'")
        slots = fetch_all(conn, "SELECT slot_code, occupied_count, capacity_tubes FROM kiln_slots")
        return {
            "stamped_lots": stamped["c"] if stamped else 0,
            "in_kiln_lots": in_kiln["c"] if in_kiln else 0,
            "slots": slots,
        }
    finally:
        conn.close()


def _get_lot(lot_id: int) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        return fetch_one(conn, "SELECT * FROM ship_lots WHERE id = ?", (lot_id,))
    finally:
        conn.close()


def _next_lot_code(conn) -> str:
    cur = conn.execute("SELECT COUNT(*) AS c FROM ship_lots")
    n = int(cur.fetchone()["c"]) + 1
    return f"LOT-{datetime.now().strftime('%Y%m%d')}-{n:04d}"
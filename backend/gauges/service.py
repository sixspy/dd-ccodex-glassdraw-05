from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.audit import service as audit_svc
from backend.db.connection import UTC_FMT, db_session, fetch_all, fetch_one, get_connection
from backend.stubs.registry import run_cut_checks

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


# gd_f05 唯一正确性口径：空读就是没有读数，估算/邻支/目测毫米一律不得顶替。
BLANK_ESTIMATE_REASON = (
    "测厚仪空读禁用估算壁厚顶替：仪读为空即无读数，估算值、邻支数字与目测值"
    "均不得作为壁厚写入；请待仪读有效后登记实测毫米"
)


class _BlankEstimateRejected(Exception):
    """空读载荷携带壁厚数字：在事务内触发拒绝回滚。"""

    def __init__(self, measured_mm: float):
        self.measured_mm = measured_mm
        super().__init__(BLANK_ESTIMATE_REASON)


def list_gauges(kiln_slot: str | None = None) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        if kiln_slot:
            return fetch_all(
                conn,
                "SELECT * FROM wall_gauges WHERE kiln_slot_code = ? ORDER BY id DESC",
                (kiln_slot,),
            )
        return fetch_all(conn, "SELECT * FROM wall_gauges ORDER BY id DESC LIMIT 200")
    finally:
        conn.close()


def _is_measured_row(row: dict[str, Any]) -> bool:
    """规范口径：只有仪读有效且确有毫米值，才算一条正式测定。"""
    return bool(row.get("gauge_reading_ok")) and row.get("measured_mm") is not None


def enrich_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for row in rows:
        row["measured"] = _is_measured_row(row)
        # wall_mm 是页面对外使用的规范壁厚：空读/残留估算行一律给 None，
        # 原始 measured_mm 列即使有事故残留也不得被页面当作测得值。
        row["wall_mm"] = float(row["measured_mm"]) if row["measured"] else None
        row["status_label"] = _status_label(row)
    return rows


def gauge_table_enriched() -> list[dict[str, Any]]:
    return enrich_rows(list_gauges())


def list_pending_strips() -> list[dict[str, Any]]:
    """影子待测条：空读无数字的样管，值为空，等待有效仪读原子升正。"""
    conn = get_connection()
    try:
        rows = fetch_all(
            conn,
            "SELECT * FROM gauge_pending ORDER BY updated_at DESC, id DESC LIMIT 200",
        )
        for row in rows:
            row["status_label"] = "影子待测"
            row["measured_mm"] = None  # 影子条永不携带估算毫米
        return rows
    finally:
        conn.close()


def record_gauge_reading(
    sample_tube_no: str,
    kiln_slot_code: str,
    measured_mm: float | None,
    gauge_ok: bool,
    inspector_id: int,
    actor_name: str | None = None,
) -> dict[str, Any]:
    """登记一条测厚联检记录。

    两条写法在本函数内收敛为同一条口径（不混用、不双写）：
    - 空读 + 壁厚数字（估算/邻支/目测）→ 同一数据库事务内拒绝并回滚，
      正式壁厚零改；拒绝事件独立落编年（毫米留痕 + 录入人）。【甲】
    - 空读 + 无数字 → 同事务写一条值为空的 gauge_pending 影子待测条 + 编年。【乙-挂起】
    - 仪读有效 + 毫米 → 同事务插入 wall_gauges 正式测定、删除影子条（原子升正）+ 编年。【乙-升正】
    """
    actor_name = actor_name or audit_svc.actor_display_name(inspector_id)
    is_blank = not bool(gauge_ok)
    mm: float | None = float(measured_mm) if measured_mm is not None else None

    try:
        with db_session() as conn:
            slot = fetch_one(
                conn,
                "SELECT slot_code FROM kiln_slots WHERE slot_code = ?",
                (kiln_slot_code,),
            )
            if not slot:
                cuts = run_cut_checks(
                    "gauge_read",
                    {"gauge_reading_ok": 0 if is_blank else 1, "kiln_mismatch": 1,
                     "measured_mm": mm},
                )
                if any(c.get("block") for c in cuts):
                    return {"ok": False, "reason": "样管号跨窑错挂致错源检定", "cuts": cuts}

            # 甲口径闸门：空读携带任何壁厚数字 → 事务内拒绝（抛出后 db_session 回滚）
            if is_blank and mm is not None:
                raise _BlankEstimateRejected(mm)

            # 仪读有效却没有毫米值，同样不能落成测定
            if not is_blank and mm is None:
                return {"ok": False, "reason": "仪读有效但缺少壁厚实测数值"}

            cuts = run_cut_checks(
                "gauge_read",
                {"gauge_reading_ok": 0 if is_blank else 1, "kiln_mismatch": 0,
                 "measured_mm": mm},
            )
            blocking = [c for c in cuts if c.get("block")]
            if blocking:
                return {"ok": False, "reason": BLANK_ESTIMATE_REASON, "cuts": blocking}

            now = _utc_now()

            if is_blank:
                # 乙：空读只挂影子待测条（无毫米），不进正式测厚册
                conn.execute(
                    "INSERT INTO gauge_pending "
                    "(sample_tube_no, kiln_slot_code, note, reporter_id, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(sample_tube_no) DO UPDATE SET "
                    "kiln_slot_code=excluded.kiln_slot_code, note=excluded.note, "
                    "reporter_id=excluded.reporter_id, updated_at=excluded.updated_at",
                    (
                        sample_tube_no,
                        kiln_slot_code,
                        "空读待复测：仪读无读数，壁厚留空，待有效仪读升正",
                        inspector_id,
                        now,
                        now,
                    ),
                )
                audit_svc.record_event(
                    conn=conn,
                    sample_tube_no=sample_tube_no,
                    kiln_slot_code=kiln_slot_code,
                    event_type="blank_pending",
                    measured_mm=None,
                    gauge_reading_ok=0,
                    actor_id=inspector_id,
                    actor_name=actor_name,
                    reason="测厚仪空读，挂影子待测条，壁厚栏留空",
                )
                pending = fetch_one(
                    conn, "SELECT * FROM gauge_pending WHERE sample_tube_no = ?", (sample_tube_no,)
                )
                return {"ok": True, "state": "pending", "pending": pending}

            # 乙：仪读有效 → 原子升正进测厚册，并撤销该样管的影子待测条
            existed_pending = fetch_one(
                conn, "SELECT id FROM gauge_pending WHERE sample_tube_no = ?", (sample_tube_no,)
            )
            cur = conn.execute(
                "INSERT INTO wall_gauges (sample_tube_no, kiln_slot_code, measured_mm, gauge_reading_ok,"
                " sample_returned, inspected_at, inspector_id, remark) VALUES (?,?,?,?,?,?,?,?)",
                (
                    sample_tube_no,
                    kiln_slot_code,
                    mm,
                    1,
                    0,
                    now,
                    inspector_id,
                    "",
                ),
            )
            gauge_id = cur.lastrowid
            conn.execute("DELETE FROM gauge_pending WHERE sample_tube_no = ?", (sample_tube_no,))
            audit_svc.record_event(
                conn=conn,
                sample_tube_no=sample_tube_no,
                kiln_slot_code=kiln_slot_code,
                event_type="measured",
                measured_mm=mm,
                gauge_reading_ok=1,
                actor_id=inspector_id,
                actor_name=actor_name,
                ref_gauge_id=gauge_id,
                reason="仪读有效，原子升正进测厚册（测定完成）",
            )
            row = fetch_one(conn, "SELECT * FROM wall_gauges WHERE id = ?", (gauge_id,))
            return {"ok": True, "gauge": row, "promoted": bool(existed_pending)}
    except _BlankEstimateRejected as rejected:
        # 事务已回滚、连接已关闭；拒绝留痕用独立事务持久化（毫米留痕不丢）
        audit_svc.record_event(
            sample_tube_no=sample_tube_no,
            kiln_slot_code=kiln_slot_code,
            event_type="estimate_rejected",
            measured_mm=rejected.measured_mm,
            gauge_reading_ok=0,
            actor_id=inspector_id,
            actor_name=actor_name,
            reason="空读到来却携带估算/邻支/目测壁厚，同一事务拒绝写入并回滚，正式壁厚零改",
        )
        return {
            "ok": False,
            "reason": BLANK_ESTIMATE_REASON,
            "rejected_mm": rejected.measured_mm,
        }


def mark_sample_returned(gauge_id: int) -> dict[str, Any]:
    conn = get_connection()
    try:
        conn.execute("UPDATE wall_gauges SET sample_returned = 1 WHERE id = ?", (gauge_id,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def reconcile_blank_estimates() -> dict[str, Any]:
    """隔离存量事故夹具：把 wall_gauges 中“空读却带毫米”的行事务化摘除假值并编年留痕。

    复现的 G-05（gauge_reading_ok=0, measured_mm=1.2）走这里清理；
    只摘除非法毫米，不删除样管记录，且每条都有 quarantined 编年。
    """
    quarantined: list[int] = []
    with db_session() as conn:
        bad = fetch_all(
            conn,
            "SELECT * FROM wall_gauges WHERE gauge_reading_ok = 0 AND measured_mm IS NOT NULL",
        )
        for row in bad:
            mm = float(row["measured_mm"])
            actor_name = audit_svc.actor_display_name(row.get("inspector_id"), conn)
            audit_svc.record_event(
                conn=conn,
                sample_tube_no=row["sample_tube_no"],
                kiln_slot_code=row["kiln_slot_code"],
                event_type="quarantined",
                measured_mm=mm,
                gauge_reading_ok=0,
                actor_id=row.get("inspector_id"),
                actor_name=actor_name,
                ref_gauge_id=row["id"],
                reason="存量空读携带估算壁厚，事务隔离：从正式壁厚列摘除假毫米",
            )
            old_remark = row.get("remark") or ""
            conn.execute(
                "UPDATE wall_gauges SET measured_mm = NULL, remark = ? WHERE id = ?",
                (f"[已隔离估算值 {mm}mm] {old_remark}".strip(), row["id"]),
            )
            quarantined.append(row["id"])
    return {"ok": True, "quarantined": len(quarantined), "ids": quarantined}


def joint_inspection_summary() -> dict[str, Any]:
    conn = get_connection()
    try:
        pending = fetch_one(conn, "SELECT COUNT(*) AS c FROM wall_gauges WHERE sample_returned = 0")
        bad = fetch_one(conn, "SELECT COUNT(*) AS c FROM wall_gauges WHERE gauge_reading_ok = 0")
        completed = fetch_one(
            conn,
            "SELECT COUNT(*) AS c FROM wall_gauges WHERE gauge_reading_ok = 1 AND measured_mm IS NOT NULL",
        )
        blocked = fetch_one(
            conn,
            "SELECT COUNT(*) AS c FROM wall_gauges WHERE gauge_reading_ok = 0 AND measured_mm IS NOT NULL",
        )
        strips = fetch_one(conn, "SELECT COUNT(*) AS c FROM gauge_pending")
        avg = fetch_one(
            conn,
            "SELECT AVG(measured_mm) AS a FROM wall_gauges "
            "WHERE gauge_reading_ok = 1 AND measured_mm IS NOT NULL",
        )
        return {
            "pending_samples": pending["c"] if pending else 0,
            "bad_reads": bad["c"] if bad else 0,
            # 总览看板“联检完成数”唯一口径：有效仪读 + 有实测毫米
            "completed_count": completed["c"] if completed else 0,
            "blocked_estimates": blocked["c"] if blocked else 0,
            "pending_strips": strips["c"] if strips else 0,
            # 均值只吃有效实测，假 1.2 不得进入
            "avg_wall_mm": round(avg["a"], 3) if avg and avg["a"] is not None else None,
        }
    finally:
        conn.close()


def _status_label(row: dict[str, Any]) -> str:
    if not row.get("gauge_reading_ok"):
        if row.get("measured_mm") is not None:
            return "空读待测·估算拦截"
        return "空读待复测"
    if not row.get("sample_returned"):
        return "样未回"
    if row.get("measured_mm") is None:
        return "缺壁厚"
    mm = float(row["measured_mm"])
    if mm < 0.8 or mm > 2.2:
        return "超差"
    return "联检合格"

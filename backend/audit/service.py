"""编年审计域：测厚毫米留痕。

gd_f05 主链路「测厚仪空读禁用估算壁厚顶替」要求每一次壁厚判定都在编年里留痕：
- measured            仪读有效，原子升正进测厚册（一条“测定完成”，带毫米与录入人）
- blank_pending       空读无数字，挂影子待测条（measured_mm 恒为 NULL）
- estimate_rejected   空读却携带估算/邻支毫米，同一事务拒绝回滚（毫米仅作拒绝留痕）
- quarantined         存量“空读+估算”事故行被事务化隔离摘除假毫米

编年只追加、不修改、不删除；拒绝事件用独立事务落库，保证回滚壁厚写入后留痕不丢。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


EVENT_LABELS = {
    "measured": "测定完成",
    "blank_pending": "空读挂待测",
    "estimate_rejected": "估算壁厚拒绝",
    "quarantined": "存量估算隔离",
}


def record_event(
    *,
    sample_tube_no: str,
    event_type: str,
    measured_mm: float | None = None,
    gauge_reading_ok: int = 0,
    actor_id: int | None = None,
    actor_name: str | None = None,
    kiln_slot_code: str | None = None,
    ref_gauge_id: int | None = None,
    reason: str = "",
    conn=None,
) -> dict[str, Any]:
    """追加一条编年事件。传入 conn 时参与调用方事务（不自行提交/关闭）。"""
    own_conn = conn is None
    db = conn or get_connection()
    try:
        cur = db.execute(
            "INSERT INTO gauge_chronicle ("
            "sample_tube_no, kiln_slot_code, event_type, measured_mm, gauge_reading_ok,"
            " actor_id, actor_name, ref_gauge_id, reason, created_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                sample_tube_no,
                kiln_slot_code,
                event_type,
                measured_mm,
                int(gauge_reading_ok or 0),
                actor_id,
                actor_name,
                ref_gauge_id,
                reason,
                _utc_now(),
            ),
        )
        if own_conn:
            db.commit()
        row = fetch_one(db, "SELECT * FROM gauge_chronicle WHERE id = last_insert_rowid()")
        if row is None:  # pragma: no cover - 防御
            return {"id": cur.lastrowid, "event_type": event_type}
        row["event_label"] = EVENT_LABELS.get(event_type, event_type)
        return row
    finally:
        if own_conn:
            db.close()


def list_events(sample_tube_no: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        if sample_tube_no:
            rows = fetch_all(
                conn,
                "SELECT * FROM gauge_chronicle WHERE sample_tube_no = ? ORDER BY id DESC LIMIT ?",
                (sample_tube_no, limit),
            )
        else:
            rows = fetch_all(
                conn,
                "SELECT * FROM gauge_chronicle ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        for row in rows:
            row["event_label"] = EVENT_LABELS.get(row.get("event_type"), row.get("event_type"))
        return rows
    finally:
        conn.close()


def actor_display_name(actor_id: int | None, conn=None) -> str | None:
    """从身份鉴权的 users 表解析录入人显示名（录入人来自登录会话 user_id）。"""
    if not actor_id:
        return None
    own_conn = conn is None
    db = conn or get_connection()
    try:
        row = fetch_one(
            db,
            "SELECT username, display_name FROM users WHERE id = ?",
            (actor_id,),
        )
        if not row:
            return None
        return row.get("display_name") or row.get("username")
    finally:
        if own_conn:
            db.close()

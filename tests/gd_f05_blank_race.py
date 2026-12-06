"""gd_f05 · 失败测争用 —— 联检席与出窑席同时提交壁厚。

场景：G-05 仪读为空，联检席(qc02)与出窑席(op01)几乎同时把邻支/估算的 1.2 mm
作为壁厚提交。验收：
  1. 两个并发请求都必须被拒（400 / ok=False），不得“双双落成测定值”；
  2. 正式壁厚册 G-05 只有复现夹具那一行，竞态不得新增任何 measured 行；
  3. 编年里恰好留下两条 estimate_rejected（各带录入人），零条 measured；
  4. 并发的空读（无数字）只允许落成一条影子待测条（唯一 + 原子 upsert）；
  5. 总览看板数据源 /gauges/summary 的联检完成数不得把 G-05 算进去。

并发走真实 uvicorn + httpx 双线程（与仓库根 race_gd_f05_blank.py 同一套驱动）。
"""
from __future__ import annotations

import json
import sqlite3
import threading

import httpx
import pytest

from gd_f05_support import (
    NEIGHBOR_MM,
    _NoSignalUvicornServer,
    db_snapshot,
    fire_dual_blank_estimate,
    free_port,
)


@pytest.fixture
def race_server(tmp_path):
    db_path = str(tmp_path / "gd_f05_race.db")
    server = _NoSignalUvicornServer(
        app=__import__("backend.main", fromlist=["app"]).app,
        port=free_port(),
        db_path=db_path,
    )
    base = server.start()
    try:
        yield base, db_path
    finally:
        server.stop()


def _login(base: str, username: str, password: str) -> str:
    r = httpx.post(
        f"{base}/api/v1/auth/login", json={"username": username, "password": password}, timeout=15
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_race_dual_seats_blank_estimate_neither_lands_as_measured(race_server):
    base, db_path = race_server
    qc = _login(base, "qc02", "qc02")   # 联检席（质检乙班，录入人 id=2）
    op = _login(base, "op01", "op01")   # 出窑席（一线甲班，录入人 id=1）

    snap_before = db_snapshot(db_path)
    assert len(snap_before["official"]) == 1 and snap_before["official"][0]["measured_mm"] == NEIGHBOR_MM

    results = fire_dual_blank_estimate(base, qc, op, sample="G-05")
    print("\n[race] 双席并发结果:", json.dumps(results, ensure_ascii=False, default=str))

    # 两个席位的请求都必须被拒绝
    for seat in ("lianijian_qc02", "chuyao_op01"):
        status, body = results[seat]
        assert status == 400, f"{seat} 应当被拒，实际 {status}: {body}"
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        assert "空读" in text or "估算" in text or "顶替" in text, text

    snap = db_snapshot(db_path)
    # 正式壁厚册：竞态后仍只有复现夹具一行（id/数值不变），没有双双落成测定值
    official = snap["official"]
    assert len(official) == 1, official
    assert official[0]["sample_tube_no"] == "G-05"
    assert float(official[0]["measured_mm"]) == NEIGHBOR_MM
    assert official[0]["gauge_reading_ok"] == 0

    # 影子待测表不得出现带 1.2 的 G-05 条
    pending = snap["pending"]
    if isinstance(pending, dict) and pending.get("__missing_table__"):
        pytest.fail("缺少 gauge_pending 影子待测表")
    assert pending == []

    # 编年：两条拒绝留痕分别记在两个录入人名下；没有任何测定完成
    chron = snap["chronicle"]
    if isinstance(chron, dict) and chron.get("__missing_table__"):
        pytest.fail("缺少 gauge_chronicle 编年审计表")
    rejected = [e for e in chron if e["event_type"] == "estimate_rejected"]
    measured = [e for e in chron if e["event_type"] == "measured"]
    assert len(rejected) == 2, chron
    actors = {e.get("actor_id") for e in rejected}
    assert actors == {1, 2}, rejected  # 出窑席 op01=1、联检席 qc02=2
    assert all(abs(float(e["measured_mm"]) - NEIGHBOR_MM) < 1e-9 for e in rejected), rejected
    assert measured == [], chron

    # 总览看板数据源：联检完成数只认有效实测（种子 ST-4401=1），G-05 不计
    r = httpx.get(f"{base}/api/v1/gauges/summary", headers={"Authorization": f"Bearer {qc}"}, timeout=15)
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary.get("completed_count") == 1, summary
    assert summary["bad_reads"] == 2, summary


def test_race_concurrent_blank_pending_creates_single_strip(race_server):
    """两个席位同时报同一条空读（无数字）：影子待测条唯一，靠事务/唯一约束原子落库。"""
    base, db_path = race_server
    qc = _login(base, "qc02", "qc02")
    op = _login(base, "op01", "op01")
    barrier = threading.Barrier(2)
    outcomes: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def submit(token: str) -> None:
        barrier.wait()
        r = httpx.post(
            f"{base}/api/v1/gauges/wall",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "sample_tube_no": "G-11",
                "kiln_slot_code": "K-A01",
                "measured_mm": None,
                "gauge_reading_ok": False,
            },
            timeout=20,
        )
        with lock:
            try:
                outcomes.append((r.status_code, r.json()))
            except Exception:  # noqa: BLE001
                outcomes.append((r.status_code, r.text))

    t1 = threading.Thread(target=submit, args=(qc,))
    t2 = threading.Thread(target=submit, args=(op,))
    t1.start(); t2.start(); t1.join(30); t2.join(30)
    print("\n[race] 并发空读待测结果:", outcomes)

    # 两条空读都应被接受为“待测”（而不是 400 拦截），但影子条只有一条
    assert all(status == 200 for status, _ in outcomes), outcomes
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        strips = [dict(r) for r in conn.execute(
            "SELECT * FROM gauge_pending WHERE sample_tube_no='G-11'"
        )]
        official = [dict(r) for r in conn.execute(
            "SELECT * FROM wall_gauges WHERE sample_tube_no='G-11'"
        )]
        events = [dict(r) for r in conn.execute(
            "SELECT event_type FROM gauge_chronicle WHERE sample_tube_no='G-11'"
        )]
    finally:
        conn.close()
    assert len(strips) == 1, strips
    assert official == []  # 空读不进正式测厚册
    assert len([e for e in events if e["event_type"] == "blank_pending"]) >= 1


def test_race_script_module_is_runnable_and_uses_dual_requests():
    """根目录 race_gd_f05_blank.py 必须存在且暴露并发驱动入口（任务书点名脚本）。"""
    import sys

    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    script = root / "race_gd_f05_blank.py"
    assert script.exists(), "缺少 race_gd_f05_blank.py 并发脚本"
    sys.path.insert(0, str(root))
    try:
        import race_gd_f05_blank as race_mod

        assert hasattr(race_mod, "run") or hasattr(race_mod, "main")
        assert hasattr(race_mod, "fire_dual")
    finally:
        if str(root) in sys.path:
            sys.path.remove(str(root))

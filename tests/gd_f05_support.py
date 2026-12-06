"""gd_f05（测厚仪空读禁用估算壁厚顶替）测试共享支撑。

三个红测文件：
- tests/gd_f05_blank_jia.py   甲：服务层同一事务拒绝估算写入、回滚、正式壁厚零改、编年留痕
- tests/gd_f05_ui_yi.py       乙：测厚联检页不得把空读显示成已测得；影子待测条 + 原子升正
- tests/gd_f05_blank_race.py  争用：联检席/出窑席并发双请求提交壁厚，不得双双落成测定值

本模块只放夹具与工具，不含测试用例。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
UI_HARNESS = TESTS_DIR / "_gd_f05_ui_harness.js"

# 复现空读夹具（任务书指定）：样管 G-05 仪读状态为空(gauge_reading_ok=0)，壁厚栏却是 1.2 mm。
G05_FIXTURE: dict[str, Any] = {
    "sample_tube_no": "G-05",
    "kiln_slot_code": "K-A01",
    "measured_mm": 1.2,
    "gauge_reading_ok": 0,
    "sample_returned": 0,
    "inspected_at": "2026-12-06T08:00:00Z",
    "inspector_id": 2,
    "remark": "空读却填入估算壁厚1.2(空读夹具复现)",
}

NEIGHBOR_MM = 1.2  # 上一支/邻支管子的估算壁厚，明令不得借过来


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def login(client, username: str, password: str) -> str:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def seed_g05(conn) -> None:
    """把 G-05 空读+1.2 的事故夹具写进指定连接。"""
    conn.execute(
        "INSERT INTO wall_gauges (sample_tube_no, kiln_slot_code, measured_mm, gauge_reading_ok,"
        " sample_returned, inspected_at, inspector_id, remark) "
        "VALUES (:sample_tube_no, :kiln_slot_code, :measured_mm, :gauge_reading_ok,"
        " :sample_returned, :inspected_at, :inspector_id, :remark)",
        G05_FIXTURE,
    )
    conn.commit()


def q(conn, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def render_gauges_page(payload: dict[str, Any]) -> dict[str, Any]:
    """用 Node + vm 加载真实 frontend/js/views/gauges.js，跑它的 render 函数。

    返回页面渲染出的表格结构（表头、每行单元格文本、是否有影子待测区块等）。
    没有 node 时抛 RuntimeError，由调用方决定 skip。
    """
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node 不可用，无法渲染前端页面")
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
        payload_path = f.name
    try:
        proc = subprocess.run(
            [node, str(UI_HARNESS), payload_path],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        try:
            os.unlink(payload_path)
        except OSError:
            pass
    if proc.returncode != 0:
        raise RuntimeError(f"UI harness 失败:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


class _NoSignalUvicornServer:
    """延迟导入 uvicorn；在后台线程跑服务且不安装信号处理器（非主线程不能装）。"""

    def __init__(self, app, port: int, db_path: str):
        import uvicorn

        self._uvicorn = uvicorn
        self._db_path = db_path
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")

        class _Server(uvicorn.Server):
            def install_signal_handlers(self) -> None:  # noqa: D401
                return None

        self.server = _Server(config)
        self.thread = threading.Thread(target=self.server.run, name="gd-f05-race-server", daemon=True)
        self.base_url = f"http://127.0.0.1:{port}"

    def start(self, timeout: float = 30.0) -> str:
        # 让 backend.db.connection 在调用时读到本库
        import backend.db.connection as connmod

        self._prev_db_path = connmod.DB_PATH
        connmod.DB_PATH = self._db_path
        os.environ["GLASSDRAW_DB"] = self._db_path

        from backend.db.connection import get_connection, init_database

        init_database(force_seed=True)
        conn = get_connection()
        try:
            seed_g05(conn)
        except Exception:
            # 重复启动同一库时夹具可能已存在
            conn.rollback()
        finally:
            conn.close()

        self.thread.start()
        import httpx

        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.base_url}/api/health", timeout=1.0)
                if r.status_code == 200 and r.json().get("status") == "ok":
                    return self.base_url
            except Exception as exc:  # noqa: BLE001
                last = exc
            time.sleep(0.1)
        raise RuntimeError(f"race server 未就绪: {last}")

    def stop(self) -> None:
        try:
            self.server.should_exit = True
            self.thread.join(timeout=10)
        finally:
            import backend.db.connection as connmod

            connmod.DB_PATH = self._prev_db_path
            os.environ.pop("GLASSDRAW_DB", None)


def fire_dual_blank_estimate(base_url: str, qc_token: str, op_token: str, sample: str = "G-05") -> dict[str, Any]:
    """联检席(qc02) 与 出窑席(op01) 用屏障对齐后并发提交同一条空读+1.2 壁厚。"""
    import httpx

    barrier = threading.Barrier(2)
    results: dict[str, tuple[int, Any]] = {}

    def _one(seat: str, token: str) -> None:
        barrier.wait()
        try:
            with httpx.Client(base_url=base_url, timeout=20) as cli:
                r = cli.post(
                    "/api/v1/gauges/wall",
                    headers=auth_header(token),
                    json={
                        "sample_tube_no": sample,
                        "kiln_slot_code": "K-A01",
                        "measured_mm": NEIGHBOR_MM,
                        "gauge_reading_ok": False,
                    },
                )
                try:
                    body = r.json()
                except Exception:  # noqa: BLE001
                    body = r.text
                results[seat] = (r.status_code, body)
        except Exception as exc:  # noqa: BLE001
            results[seat] = ("EXC", repr(exc))

    t_qc = threading.Thread(target=_one, args=("lianijian_qc02", qc_token))
    t_op = threading.Thread(target=_one, args=("chuyao_op01", op_token))
    t_qc.start()
    t_op.start()
    t_qc.join(timeout=30)
    t_op.join(timeout=30)
    return results


def db_snapshot(db_path: str) -> dict[str, Any]:
    """直接查库，给出 G-05 正式壁厚行、待测条与编年事件快照（供断言）。"""
    import sqlite3

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        official = [dict(r) for r in conn.execute(
            "SELECT id, sample_tube_no, measured_mm, gauge_reading_ok, sample_returned, inspector_id, remark"
            " FROM wall_gauges WHERE sample_tube_no = ? ORDER BY id", ("G-05",)
        )]
        try:
            pending = [dict(r) for r in conn.execute(
                "SELECT id, sample_tube_no, kiln_slot_code, reporter_id FROM gauge_pending WHERE sample_tube_no = ?",
                ("G-05",),
            )]
        except sqlite3.OperationalError:
            pending = {"__missing_table__": "gauge_pending"}
        try:
            chronicle = [dict(r) for r in conn.execute(
                "SELECT id, sample_tube_no, event_type, measured_mm, actor_id, actor_name, reason"
                " FROM gauge_chronicle WHERE sample_tube_no = ? ORDER BY id", ("G-05",)
            )]
        except sqlite3.OperationalError:
            chronicle = {"__missing_table__": "gauge_chronicle"}
        return {"official": official, "pending": pending, "chronicle": chronicle}
    finally:
        conn.close()


if __name__ == "__main__":  # 便于手工冒烟
    print("gd_f05_support loaded; node =", shutil.which("node"))
    sys.exit(0)

#!/usr/bin/env python3
"""glassdraw-05 争用复现/验收脚本：race_gd_f05_blank.py

以并发双请求提交壁厚：
  - 联检席 qc02（质检乙班，录入人 id=2）
  - 出窑席 op01（拉管一线甲班，录入人 id=1）
  两席在屏障对齐后同时 POST /api/v1/gauges/wall，
  载荷均为样管 G-05、仪读状态“空读”、壁厚 1.2 mm（邻支/估算值）。

验收口径：两个请求都必须被同一事务闸门拒绝；正式壁厚册 G-05 零新增测定行；
编年留下两条 estimate_rejected（分属两个录入人），零条 measured。

用法：
  python race_gd_f05_blank.py                     # 自启临时库 + uvicorn，跑完退出
  python race_gd_f05_blank.py --base-url http://127.0.0.1:13411
  python race_gd_f05_blank.py --port 13419 --keep-db
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TESTS_DIR = ROOT / "tests"
for p in (str(TESTS_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import httpx  # noqa: E402

from gd_f05_support import (  # noqa: E402
    NEIGHBOR_MM,
    _NoSignalUvicornServer,
    db_snapshot,
    fire_dual_blank_estimate,
    free_port,
)

SAMPLE = "G-05"


def fire_dual(base_url: str, qc_token: str, op_token: str, sample: str = SAMPLE) -> dict:
    """并发双请求入口（供 pytest 与命令行共用）。"""
    return fire_dual_blank_estimate(base_url, qc_token, op_token, sample=sample)


def login(base_url: str, username: str, password: str) -> str:
    r = httpx.post(
        f"{base_url}/api/v1/auth/login",
        json={"username": username, "password": password},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["token"]


def _report(results: dict, snap: dict | None) -> tuple[bool, list[str]]:
    ok = True
    lines: list[str] = []
    lines.append("== 并发双请求结果 ==")
    for seat, (status, body) in results.items():
        lines.append(f"  {seat}: HTTP {status}  body={json.dumps(body, ensure_ascii=False)[:300]}")
        if status != 400:
            ok = False
            lines.append(f"  ✗ {seat} 未被拒绝（期望 400）")
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        if not any(k in text for k in ("空读", "估算", "顶替")):
            ok = False
            lines.append(f"  ✗ {seat} 拒绝理由未点明空读/估算顶替")

    if snap is not None:
        lines.append("== 库内快照 ==")
        lines.append(json.dumps(snap, ensure_ascii=False, indent=2, default=str))
        official = snap.get("official", [])
        if len(official) != 1 or float(official[0].get("measured_mm") or -1) != NEIGHBOR_MM:
            ok = False
            lines.append("  ✗ 正式壁厚册 G-05 状态被竞态改动（应只剩复现夹具 1.2/空读 一行）")
        chron = snap.get("chronicle", [])
        if isinstance(chron, dict):
            ok = False
            lines.append(f"  ✗ 编年审计表缺失: {chron}")
        else:
            rejected = [e for e in chron if e.get("event_type") == "estimate_rejected"]
            measured = [e for e in chron if e.get("event_type") == "measured"]
            if len(rejected) != 2 or {e.get("actor_id") for e in rejected} != {1, 2}:
                ok = False
                lines.append(f"  ✗ 拒绝留痕应为两条且录入人为 1/2，实际: {rejected}")
            if measured:
                ok = False
                lines.append(f"  ✗ 空读估算竟出现测定完成留痕: {measured}")
        pending = snap.get("pending", [])
        if isinstance(pending, dict):
            ok = False
            lines.append(f"  ✗ 影子待测表缺失: {pending}")
        elif pending:
            ok = False
            lines.append(f"  ✗ G-05 不应在影子待测条里留估算: {pending}")
    return ok, lines


def run(base_url: str | None = None, port: int | None = None, keep_db: bool = False) -> int:
    server = None
    db_path = None
    if base_url is None:
        workdir = Path(tempfile.mkdtemp(prefix="gd_f05_race_"))
        db_path = workdir / "race_gd_f05.db"
        server = _NoSignalUvicornServer(
            app=__import__("backend.main", fromlist=["app"]).app,
            port=port or free_port(),
            db_path=str(db_path),
        )
        base_url = server.start()
        print(f"[race] 自启服务 {base_url} 库={db_path}")
    else:
        print(f"[race] 打已运行服务 {base_url}（跳过库内快照）")

    try:
        qc = login(base_url, "qc02", "qc02")
        op = login(base_url, "op01", "op01")
        results = fire_dual(base_url, qc, op)
        snap = db_snapshot(str(db_path)) if db_path is not None else None
        ok, lines = _report(results, snap)
        print("\n".join(lines))

        try:
            summary = httpx.get(
                f"{base_url}/api/v1/gauges/summary",
                headers={"Authorization": f"Bearer {qc}"},
                timeout=15,
            ).json()
            print("[race] /gauges/summary =", json.dumps(summary, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            print(f"[race] summary 查询失败: {exc}")

        print("\n[race] 结论:", "PASS —— 空读估算双双被拒，无测定值落库" if ok else "FAIL —— 存在假绿/竞态落值")
        if keep_db and db_path is not None:
            print(f"[race] 保留数据库: {db_path}")
        return 0 if ok else 1
    finally:
        if server is not None:
            server.stop()
            if not keep_db and db_path is not None:
                try:
                    db_path.unlink()
                except OSError:
                    pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="gd_f05 空读估算双席并发争用脚本")
    ap.add_argument("--base-url", default=None, help="已运行的服务地址，如 http://127.0.0.1:13411")
    ap.add_argument("--port", type=int, default=None, help="自启服务端口（默认随机）")
    ap.add_argument("--keep-db", action="store_true", help="保留临时竞态库")
    args = ap.parse_args(argv)
    return run(base_url=args.base_url, port=args.port, keep_db=args.keep_db)


if __name__ == "__main__":
    raise SystemExit(main())

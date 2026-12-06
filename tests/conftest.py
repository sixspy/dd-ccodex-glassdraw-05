"""pytest 公共夹具：每个 gd_f05 用例使用独立临时库并复现 G-05 空读夹具。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# 任何 backend 导入之前定下测试库默认值；test_smoke 仍会显式指向 data/test_glassdraw.db。
os.environ.setdefault("GLASSDRAW_DB", str(ROOT / "data" / "test_glassdraw.db"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gd_f05_support import G05_FIXTURE, auth_header, login, seed_g05  # noqa: E402


@pytest.fixture
def gd_db(tmp_path, monkeypatch) -> str:
    """独立临时库：建表 + 种子 + G-05 空读/1.2 夹具。"""
    db_path = tmp_path / "gd_f05_case.db"
    monkeypatch.setenv("GLASSDRAW_DB", str(db_path))

    import backend.config as config
    import backend.db.connection as connmod

    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    monkeypatch.setattr(connmod, "DB_PATH", str(db_path))

    from backend.db.connection import get_connection, init_database

    init_database(force_seed=True)
    conn = get_connection()
    try:
        seed_g05(conn)
    finally:
        conn.close()
    return str(db_path)


@pytest.fixture
def gd_client(gd_db):
    from fastapi.testclient import TestClient

    from backend.main import app

    with TestClient(app) as client:
        yield client


@pytest.fixture
def gd_tokens(gd_client) -> dict[str, str]:
    return {
        "qc": login(gd_client, "qc02", "qc02"),   # 质检乙班：测厚联检席
        "op": login(gd_client, "op01", "op01"),  # 拉管一线甲班：出窑席
    }


@pytest.fixture
def gd_headers(gd_tokens) -> dict[str, dict[str, str]]:
    return {"qc": auth_header(gd_tokens["qc"]), "op": auth_header(gd_tokens["op"])}

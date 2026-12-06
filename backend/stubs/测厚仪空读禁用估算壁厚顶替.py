from __future__ import annotations

from typing import Any

CUT_NAME = "测厚仪空读禁用估算壁厚顶替"
PRIMARY_SCENE = "gauge_read"


def evaluate(scene: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """空桩切口：测厚仪空读禁用估算壁厚顶替。

    精确口径（glassdraw-05）：仪读状态为空(gauge_reading_ok=0)时，
    只要到来的载荷里带了壁厚数字（估算/邻支/目测值，ctx.measured_mm 非空），
    就必须拦截；空读且无数字属于合法的“影子待测”登记，不在本切口拦截范围。
    """
    if scene != PRIMARY_SCENE:
        return {"cut": CUT_NAME, "block": False, "skipped": True}
    block = _should_block(ctx)
    return {
        "cut": CUT_NAME,
        "block": block,
        "scene": scene,
        "message": "测厚仪空读禁用估算壁厚顶替" if block else "放行",
        "stub": True,
    }


def _should_block(ctx: dict[str, Any]) -> bool:
    if int(ctx.get("gauge_reading_ok", 1)) != 0:
        return False
    mm = ctx.get("measured_mm", None)
    return mm is not None

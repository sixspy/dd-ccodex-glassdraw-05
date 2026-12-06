from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend.audit import service as audit_svc
from backend.gauges import service as gauge_svc
from backend.identity.routes import _require_session

router = APIRouter(prefix="/gauges", tags=["gauges"])


class GaugeBody(BaseModel):
    sample_tube_no: str = Field(min_length=1, max_length=64)
    kiln_slot_code: str = Field(min_length=1, max_length=64)
    measured_mm: float | None = None
    gauge_reading_ok: bool = True


@router.get("/wall")
def wall_gauges(kiln_slot: str | None = None, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    if kiln_slot:
        items = gauge_svc.enrich_rows(gauge_svc.list_gauges(kiln_slot))
    else:
        items = gauge_svc.gauge_table_enriched()
    return {"items": items, "pending": gauge_svc.list_pending_strips()}


@router.post("/wall")
def post_gauge(body: GaugeBody, authorization: str | None = Header(default=None)) -> dict:
    session = _require_session(authorization)
    result = gauge_svc.record_gauge_reading(
        body.sample_tube_no,
        body.kiln_slot_code,
        body.measured_mm,
        body.gauge_reading_ok,
        session["user_id"],
        actor_name=session.get("username"),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("reason") or result.get("cuts"))
    return result


@router.post("/wall/{gauge_id}/return")
def sample_return(gauge_id: int, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return gauge_svc.mark_sample_returned(gauge_id)


@router.get("/summary")
def summary(authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return gauge_svc.joint_inspection_summary()


@router.get("/pending")
def pending_strips(authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": gauge_svc.list_pending_strips()}


@router.get("/chronicle")
def chronicle(sample_tube_no: str | None = None, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": audit_svc.list_events(sample_tube_no)}


@router.post("/reconcile")
def reconcile(authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return gauge_svc.reconcile_blank_estimates()

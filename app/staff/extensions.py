from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select

from app.db.models import ExtensionRequest, Facility, Household
from app.staff.auth import csrf_token, require_staff
from app.staff.presentation import render
from app.staff.tickets import StaffDB
from app.web_ui import KINDS, demo_complex_name, request_detail

router = APIRouter(prefix="/staff", dependencies=[Depends(require_staff)])


@router.get("/requests")
def list_requests(request: Request, db: StaffDB, kind: str = ""):
    if kind and kind not in KINDS:
        raise HTTPException(422, "지원하는 요청 유형을 선택해 주세요.")
    query = (
        select(ExtensionRequest, Household).join(Household).where(ExtensionRequest.kind.in_(KINDS))
        .order_by(ExtensionRequest.created_at.desc(), ExtensionRequest.id.desc())
    )
    if kind:
        query = query.where(ExtensionRequest.kind == kind)
    facilities = {facility.code: facility.name for facility in db.scalars(select(Facility))}
    counts = dict.fromkeys(KINDS, 0)
    counts.update(db.execute(
        select(ExtensionRequest.kind, func.count()).where(ExtensionRequest.kind.in_(KINDS))
        .group_by(ExtensionRequest.kind)
    ).all())
    rows = [(item, home, request_detail(item)) for item, home in db.execute(query)]
    return render(
        request, "requests.html", section="requests", csrf=csrf_token(request), rows=rows,
        complex_name=demo_complex_name(db), kinds=KINDS, counts=counts, facilities=facilities, selected_kind=kind,
    )

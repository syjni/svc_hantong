"""Read-only pages for residents with a signed household link."""
import os
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, load_only

from app.actions.deadline import KST, korean_datetime
from app.actions.extensions import DEVICE_LABELS
from app.db.models import ExtensionRequest, Facility, Fee, Household, Notice, Ticket, VirtualDevice
from app.db.access import HouseholdSession, web_engine
from app.web_ui import KINDS, SHARED_TEMPLATES, matches_public_host, request_detail

router = APIRouter(prefix="/home")
templates = Jinja2Templates(directory=SHARED_TEMPLATES)
templates.env.globals.update(
    when=korean_datetime,
    request_detail=request_detail,
    statuses={"RECEIVED": "접수", "NEEDS_INFO": "확인 중", "SCHEDULED": "방문 예정", "DONE": "완료"},
    devices={**DEVICE_LABELS, "bedroom_light": "안방 불"},
)
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}
COOKIE = "hantong_resident"
LIFETIME = 24 * 60 * 60


def signer():
    secret = os.environ.get("HOME_LINK_SECRET", "").strip()
    if len(secret) < 32:
        raise HTTPException(503, "입주민 링크 설정이 필요해요.", headers=HEADERS)
    return URLSafeTimedSerializer(secret, salt="resident-home")


def home_db():
    with HouseholdSession(web_engine("ht_home")) as db:
        yield db


DB = Annotated[Session, Depends(home_db)]


def verified_id(token: str | None) -> int:
    denied = HTTPException(403, "문자로 받은 링크를 다시 확인해 주세요.", headers=HEADERS)
    if not token or len(token) > 512:
        raise denied
    try:
        household_id = signer().loads(token, max_age=LIFETIME)
    except BadData:
        raise denied from None
    if type(household_id) is not int or not 0 < household_id <= 2147483647:
        raise denied
    return household_id


def resident(request: Request, db: DB) -> Household:
    if "token" in request.query_params and request.url.path != "/home":
        raise HTTPException(403, "문자로 받은 링크를 다시 확인해 주세요.", headers=HEADERS)
    cookie = request.cookies.get(COOKIE, request.cookies.get("hantong_home"))
    household_id = verified_id(request.query_params.get("token", cookie))
    db.info["household_id"] = household_id
    home = db.get(Household, household_id, options=[load_only(
        Household.id, Household.complex_id, Household.building, Household.unit, raiseload=True,
    )])
    if home is None or home.complex_id is None:
        raise HTTPException(403, "세대를 확인할 수 없어요.", headers=HEADERS)
    return home


Home = Annotated[Household, Depends(resident)]


def tickets(home: Household):
    return select(Ticket).options(load_only(
        Ticket.id, Ticket.ticket_no, Ticket.location, Ticket.symptom, Ticket.defect_type, Ticket.status,
        Ticket.urgent, Ticket.received_at, Ticket.visit_at, raiseload=True,
    )).where(Ticket.household_id == home.id).order_by(
        Ticket.urgent.desc(), Ticket.received_at.desc().nulls_last(), Ticket.id.desc(),
    )


def bookings(home: Household):
    return (
        select(ExtensionRequest, Facility.name)
        .options(load_only(ExtensionRequest.id, ExtensionRequest.kind, ExtensionRequest.resource,
                           ExtensionRequest.detail, ExtensionRequest.scheduled_at, raiseload=True))
        .outerjoin(Facility, Facility.code == ExtensionRequest.resource)
        .where(ExtensionRequest.household_id == home.id,
               ExtensionRequest.kind.in_(KINDS))
        .order_by(ExtensionRequest.created_at.desc(), ExtensionRequest.id.desc())
    )


def notices(home: Household):
    return select(Notice).where(
        Notice.complex_id == home.complex_id, Notice.is_active.is_(True),
        or_(Notice.building.is_(None), Notice.building == home.building),
    ).order_by(Notice.created_at.desc().nulls_last(), Notice.id.desc())


def render(request, section, **context):
    return templates.TemplateResponse(
        request=request, name="resident.html" if section == "detail" else "home.html",
        context={"section": section, **context}, headers=HEADERS,
    )


@router.get("")
def dashboard(request: Request, db: DB, home: Home):
    # Upgrade an existing signed /home cookie without extending the signed lifetime.
    if "token" in request.query_params or COOKIE not in request.cookies:
        token = request.query_params.get("token") or request.cookies["hantong_home"]
        response = RedirectResponse("/home", status_code=303, headers=HEADERS)
        secure = request.url.scheme == "https" or matches_public_host(request.url.netloc)
        response.set_cookie(
            COOKIE, token, path="/", max_age=LIFETIME,
            httponly=True, samesite="lax", secure=secure,
        )
        response.delete_cookie("hantong_home", path="/home")
        return response
    month = datetime.now(KST).date().replace(day=1)
    return render(
        request, "home", home=home,
        tickets=db.scalars(tickets(home).where(Ticket.status != "DONE").limit(3)).all(),
        bookings=db.execute(bookings(home).limit(3)).all(),
        equipment=db.scalars(select(VirtualDevice).where(
            VirtualDevice.household_id == home.id,
        ).order_by(VirtualDevice.code.desc())).all(),
        fee=db.scalar(select(Fee).where(Fee.household_id == home.id, Fee.bill_month == month)),
        notices=db.scalars(notices(home).limit(2)).all(),
    )


@router.get("/tickets")
def ticket_list(request: Request, db: DB, home: Home):
    return render(request, "tickets", tickets=db.scalars(tickets(home)).all())


@router.get("/tickets/{ticket_id}")
def ticket_detail(ticket_id: int, request: Request, db: DB, home: Home):
    ticket = db.scalar(tickets(home).where(Ticket.id == ticket_id))
    if ticket is None:
        raise HTTPException(404, "접수 내역을 찾을 수 없어요.", headers=HEADERS)
    return render(request, "detail", ticket=ticket)


@router.get("/bookings")
def booking_list(request: Request, db: DB, home: Home):
    return render(request, "bookings", bookings=db.execute(bookings(home)).all())


@router.get("/notices")
def notice_list(request: Request, db: DB, home: Home):
    return render(request, "notices", notices=db.scalars(notices(home)).all())

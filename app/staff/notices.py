from datetime import UTC, datetime, time, timedelta
from itertools import groupby
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.actions.deadline import KST
from app.actions.send_sms import simulate_notice_sms
from app.db.models import Complex, Notice, NoticeSMS
from app.staff.auth import csrf_token, redirect, require_csrf, require_staff
from app.staff.presentation import local_time, render
from app.staff.tickets import StaffDB

router = APIRouter(prefix="/staff", dependencies=[Depends(require_staff)])
TOPICS = ("승강기", "단수", "정전", "소독", "주차장", "청소", "공사", "행사", "기타")
BUILDINGS = ("101", "102", "103", "104", "105")


class NoticeForm(BaseModel):
    title: str = ""
    body: str = ""
    topic: str = ""
    building: str = ""
    starts_at: str = ""
    ends_at: str = ""
    is_active: bool = False
    notify_residents: bool = False


def _complex_id(db: Session) -> int:
    complex_id = db.scalar(select(Complex.id).where(Complex.kapt_code == "HANTONG-DEMO"))
    if complex_id is None:
        raise HTTPException(503, "가상 단지 시드를 먼저 불러와 주세요.")
    return complex_id


def _notice(db: Session, complex_id: int, notice_id: int, *, lock: bool = False) -> Notice:
    query = select(Notice).where(Notice.id == notice_id, Notice.complex_id == complex_id)
    notice = db.scalars(query.with_for_update() if lock else query).one_or_none()
    if notice is None:
        raise HTTPException(404, "공지를 찾을 수 없어요.")
    return notice


def _page(
    request: Request, db: Session, complex_id: int, *, editing: Notice | None = None,
    form: NoticeForm | None = None, saved: bool = False, notified: bool = False, error: str = "",
):
    if form is None:
        form = NoticeForm(is_active=True) if editing is None else NoticeForm(
            title=editing.title, body=editing.body, topic=editing.topic, building=editing.building or "",
            starts_at=local_time(editing.starts_at, "%Y-%m-%dT%H:%M"),
            ends_at=local_time(editing.ends_at, "%Y-%m-%dT%H:%M"),
            is_active=bool(editing.is_active),
        )
    entries = db.scalars(
        select(Notice).where(Notice.complex_id == complex_id)
        .order_by(Notice.updated_at.desc().nulls_last(), Notice.id.desc())
    ).all()
    sent = db.execute(
        select(NoticeSMS.notice_id, func.count().label("total"), func.min(NoticeSMS.body).label("body"))
        .join(Notice).where(Notice.complex_id == complex_id).group_by(NoticeSMS.notice_id)
    ).all()
    now = datetime.now(KST)
    day_start = datetime.combine(now.date(), time.min, KST)
    day_end = day_start + timedelta(days=1)
    today, other = [], []
    states = {}
    for notice in entries:
        upcoming = notice.starts_at is not None and notice.starts_at > now
        expired = notice.ends_at is not None and notice.ends_at <= now
        states[notice.id] = (
            "private" if not notice.is_active else "expired" if expired else "upcoming" if upcoming else "live"
        )
        during_day = (notice.is_active
                      and (notice.starts_at is None or notice.starts_at < day_end)
                      and (notice.ends_at is None or notice.ends_at > day_start))
        (today if during_day else other).append(notice)
    today.sort(key=lambda notice: (notice.building or "", notice.starts_at or datetime.min.replace(tzinfo=UTC)))
    today_by_building = [
        (building, list(notices)) for building, notices in groupby(today, key=lambda notice: notice.building)
    ]
    complex_ = db.get(Complex, complex_id)
    return render(
        request, "notices.html", section="notices", csrf=csrf_token(request), entries=entries, form=form,
        editing=editing, topics=TOPICS, buildings=BUILDINGS, saved=saved, error=error,
        today_by_building=today_by_building, other=other, states=states,
        modified={n.id: min(n.updated_at, now) for n in entries if n.updated_at},
        counts={state: list(states.values()).count(state) for state in ("live", "upcoming")},
        complex_name=complex_.name, office_phone=complex_.office_phone,
        sent={message.notice_id: message for message in sent}, notified=notified,
        status=422 if error else 200,
    )


def _parse_datetime(value: str) -> datetime | None:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=KST) if value else None


def _save(
    request: Request, db: Session, complex_id: int, form: NoticeForm, editing: Notice | None = None,
):
    title, body = form.title.strip(), form.body.strip()
    notify = editing is None and form.notify_residents
    try:
        if not title or not body or len(title) > 100 or len(body) > 2000:
            raise ValueError("제목은 100자, 내용은 2,000자 이내로 모두 입력해 주세요.")
        if form.topic not in TOPICS or form.building not in ("", *BUILDINGS):
            raise ValueError("종류와 대상 동을 확인해 주세요.")
        if notify and not form.is_active:
            raise ValueError("입주민에게 알리려면 공지 공개도 선택해 주세요.")
        try:
            starts_at, ends_at = _parse_datetime(form.starts_at), _parse_datetime(form.ends_at)
        except ValueError as exc:
            raise ValueError("게시 시작과 종료 날짜를 확인해 주세요.") from exc
        if starts_at is not None and ends_at is not None and ends_at <= starts_at:
            raise ValueError("게시 종료는 시작보다 늦어야 해요.")
    except ValueError as exc:
        return _page(request, db, complex_id, editing=editing, form=form, error=str(exc))

    notice = editing if editing is not None else Notice(complex_id=complex_id)
    notice.title, notice.body = title, body
    notice.topic, notice.building = form.topic, form.building or None
    notice.starts_at, notice.ends_at = starts_at, ends_at
    notice.is_active = form.is_active
    notice.updated_at = datetime.now(UTC)
    db.add(notice)
    no_recipients = False
    if notify:
        db.flush()
        simulate_notice_sms(db, notice, notice.updated_at)
        no_recipients = not db.scalar(select(NoticeSMS.notice_id).where(NoticeSMS.notice_id == notice.id).limit(1))
    db.commit()
    return redirect("/staff/notices?saved=1&no_recipients=1" if no_recipients else "/staff/notices?saved=1")


@router.get("/notices")
def list_notices(
    request: Request, db: StaffDB, edit: int | None = None, saved: bool = False, no_recipients: bool = False,
):
    complex_id = _complex_id(db)
    editing = _notice(db, complex_id, edit) if edit is not None else None
    return _page(request, db, complex_id, editing=editing, saved=saved, notified=no_recipients)


@router.post("/notices", dependencies=[Depends(require_csrf)])
def create_notice(request: Request, db: StaffDB, form: Annotated[NoticeForm, Form()]):
    return _save(request, db, _complex_id(db), form)


@router.post("/notices/{notice_id}", dependencies=[Depends(require_csrf)])
@router.patch("/notices/{notice_id}", dependencies=[Depends(require_csrf)])
def update_notice(request: Request, db: StaffDB, notice_id: int, form: Annotated[NoticeForm, Form()]):
    complex_id = _complex_id(db)
    return _save(request, db, complex_id, form, _notice(db, complex_id, notice_id, lock=True))

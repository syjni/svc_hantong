import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.actions.deadline import KST, korean_datetime
from app.actions.extensions import ExtensionSubmission, available_slots
from app.db.models import ExtensionRequest, Facility, Household
from app.dialog.schedule import PERIOD, meeting_time, spoken_clock, spoken_date
from app.dialog.state_machine import CONFIRMED, REJECTED
from app.dialog.templates import BUTTON_CONFIRMATION, FURTHER_HELP
from app.safety.config import compact

FACILITIES = {"헬스장": "gym", "체력단련실": "gym", "독서실": "study", "게스트하우스": "guest"}
RESERVATION_INTAKE = "RESERVATION_INTAKE"
RESERVATION_CONFIRM = "RESERVATION_CONFIRM"
RESERVATION_CHOICE = "RESERVATION_CHOICE"
RESERVATION_DONE = "RESERVATION_DONE"
UNVERIFIED = "등록된 세대가 확인되지 않아 요청을 진행할 수 없어요. 관리사무소에 문의해 주세요."
CANCELED = "요청을 취소했어요."
ASK_FACILITY = "어느 시설을 예약할까요? 헬스장, 독서실, 게스트하우스 중에서 말씀해 주세요."
ASK_DATE = "예약할 날짜를 말씀해 주세요."
ASK_TIME = "몇 시에 예약할까요?"
ASK_CHANGE = "어느 부분을 바꿀까요?"
AVAILABLE = "예약할 수 있는 시간을 찾았어요."
NO_SLOT = "그 시간은 예약할 수 없어요."
NO_ALTERNATIVE = "가까운 시간에도 빈자리가 없어요. 다른 날짜를 말씀해 주세요."
ASK_CHOICE = "첫 번째나 두 번째 시간을 골라 주세요."
RESERVED = "예약됐어요."
FIXED_PROMPTS = (UNVERIFIED, CANCELED, ASK_FACILITY, ASK_DATE, ASK_TIME, ASK_CHANGE, AVAILABLE, NO_SLOT,
                 NO_ALTERNATIVE, ASK_CHOICE, RESERVED)
CANCEL = re.compile(r"취소|(?:예약|신청)(?:은|는|을|를)?\s*(?:안\s*할|하지\s*[마않]|하고\s*싶지)|그만할")


def facility_code(text: str) -> str | None:
    text = compact(text)
    return next((code for name, code in FACILITIES.items() if name in text), None)


def is_reservation(text: str) -> bool:
    value = compact(text)
    return (
        "예약" in value and (facility_code(value) is not None or not re.search(r"기사|수리|방문|공지|차량|진료", value))
    )


@dataclass(frozen=True)
class ExtensionReply:
    text: str
    state: str
    submission: ExtensionSubmission | None = None


class ExtensionFlow:
    def __init__(self) -> None:
        self.seq = 0
        self.call_id: int | None = None
        self.active = False
        self.resource: str | None = None
        self.day: date | None = None
        self.clock: tuple[int, int, str | None] | None = None
        self.period: str | None = None
        self.selected: datetime | None = None
        self.options: tuple[datetime, ...] = ()

    @property
    def can_confirm(self) -> bool:
        return self.active and self.selected is not None

    def reset(self) -> None:
        seq, call_id = self.seq, self.call_id
        self.__init__()
        self.seq, self.call_id = seq, call_id

    def accept(
        self, text: str, sessions: sessionmaker[Session], home_id: int | None, now: datetime,
        rewrite: Callable[[str, str], str | None],
    ) -> ExtensionReply | None:
        if not self.active and not is_reservation(text):
            return None
        if CANCEL.search(text):
            self.reset()
            return ExtensionReply(CANCELED, RESERVATION_DONE)
        if home_id is None:
            return ExtensionReply(UNVERIFIED, RESERVATION_DONE)
        starting = not self.active
        if starting:
            self.seq += 1
            self.active = True
        answer = text.strip().rstrip(" .!?。？！")
        if self.can_confirm and answer in CONFIRMED:
            return ExtensionReply("", RESERVATION_DONE, ExtensionSubmission(self.seq, "reservation", self.resource, self.selected))
        if self.can_confirm and answer in REJECTED:
            self.selected = None
            return ExtensionReply(ASK_CHANGE, RESERVATION_INTAKE)

        with sessions() as db:
            home = db.get(Household, home_id)
            if home is None or home.complex_id is None:
                self.reset()
                return ExtensionReply(UNVERIFIED, RESERVATION_DONE)
            choice = self._choose(answer)
            if choice:
                self.day = choice.astimezone(KST).date()
                self.clock = choice.astimezone(KST).hour, 0, "확정"
                self.period = None
            elif not self._extract(answer, now) and (not starting or not self.resource):
                if corrected := rewrite("reservation", answer):
                    self._extract(corrected, now)
            return self._offer(db, home, now)

    def _choose(self, text: str) -> datetime | None:
        if self.options and re.fullmatch(r"첫\s*번째(?:요)?|첫째(?:요)?|처음\s*시간(?:이요)?", text):
            return self.options[0]
        if len(self.options) == 2 and re.fullmatch(r"두\s*번째(?:요)?|둘째(?:요)?", text):
            return self.options[1]
        return None

    def _extract(self, text: str, now: datetime) -> bool:
        text = re.split(r"말고|아니라", text)[-1]
        resource, day, clock = facility_code(text), spoken_date(text, now.astimezone(KST).date()), spoken_clock(text)
        period = PERIOD.search(text)
        if resource:
            self.resource = resource
        if day:
            self.day = day
        if clock or period:
            self.clock = clock
            self.period = period[0] if period and not clock else None
        return bool(resource or day or clock or period)

    def _offer(self, db: Session, home: Household, now: datetime) -> ExtensionReply:
        self.selected = None
        if self.resource is None or (facility := db.get(Facility, self.resource)) is None:
            return ExtensionReply(ASK_FACILITY, RESERVATION_INTAKE)
        if self.day is None or self.day < now.astimezone(KST).date():
            return ExtensionReply(ASK_DATE, RESERVATION_INTAKE)
        if self.clock is None and self.period is None:
            return ExtensionReply(ASK_TIME, RESERVATION_INTAKE)
        available = available_slots(db, facility, home, self.day, now)
        booked = db.scalar(select(ExtensionRequest.scheduled_at).where(
            ExtensionRequest.idempotency_key == f"{self.call_id}:{self.seq}", ExtensionRequest.resource == self.resource,
        ))
        if booked and booked > now and booked not in available:
            available = sorted([*available, booked.astimezone(KST)])
        if self.clock:
            hour, minute, period = self.clock
            if not period and 1 <= hour < 12 and hour < facility.opens <= hour + 12 < facility.closes:
                hour += 12
            target = meeting_time(self.day, hour, minute)
            matching = [target] if target in available else []
        else:
            start_hour, end_hour = {
                "오전": (0, 12), "아침": (0, 12), "오후": (12, 24), "저녁": (18, 24),
            }[self.period]
            target = meeting_time(self.day, max(start_hour, facility.opens))
            matching = [slot for slot in available if slot.date() == self.day and start_hour <= slot.hour < end_hour]
        if matching:
            self.selected = matching[0]
            self.options = ()
            return ExtensionReply(
                f"{AVAILABLE} {facility.name}, {korean_datetime(self.selected)}로 예약할까요? {BUTTON_CONFIRMATION}",
                RESERVATION_CONFIRM,
            )
        self.options = tuple(sorted(available, key=lambda slot: (abs(slot - target), slot))[:2])
        if not self.options:
            return ExtensionReply(f"{NO_SLOT} {NO_ALTERNATIVE}", RESERVATION_INTAKE)
        times = ", ".join(korean_datetime(slot) for slot in self.options)
        return ExtensionReply(f"{NO_SLOT} {times}에 자리가 있어요. {ASK_CHOICE}", RESERVATION_CHOICE)

    def unavailable(self, db: Session, home: Household, now: datetime) -> ExtensionReply:
        return self._offer(db, home, now)

    def receipt(self, request: ExtensionRequest) -> str:
        sms = " 문자로도 보내 드릴게요." if request.sms_status == "SIMULATED" else ""
        return f"{RESERVED}{sms} {FURTHER_HELP}"

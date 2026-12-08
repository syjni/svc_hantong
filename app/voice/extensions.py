import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.actions.deadline import KST, korean_datetime
from app.actions.extensions import ExtensionSubmission, available_slots
from app.db.models import ExtensionRequest, Facility, Household
from app.dialog.schedule import DAY, PERIOD, meeting_time, spoken_clock, spoken_date
from app.dialog.state_machine import CONFIRMED, REJECTED
from app.dialog.templates import BUTTON_CONFIRMATION, FURTHER_HELP
from app.safety.config import compact

FACILITIES = {"헬스장": "gym", "체력단련실": "gym", "독서실": "study", "게스트하우스": "guest"}
RESERVATION_INTAKE = "RESERVATION_INTAKE"
RESERVATION_CONFIRM = "RESERVATION_CONFIRM"
RESERVATION_CHOICE = "RESERVATION_CHOICE"
RESERVATION_DONE = "RESERVATION_DONE"
SERVICE_INTAKE = "SERVICE_INTAKE"
SERVICE_CONFIRM = "SERVICE_CONFIRM"
SERVICE_DONE = "SERVICE_DONE"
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
ASK_SERVICE_DATE = "언제 필요하세요? 원하시는 날짜를 말씀해 주세요."
ASK_SERVICE_DETAIL = "어떤 도움이 필요한지 말씀해 주세요."
SERVICE_READY = "요청 내용을 확인했어요."
SERVICE_SAVED = "생활 서비스 요청을 담당자에게 남겼어요."
FIXED_PROMPTS = (UNVERIFIED, CANCELED, ASK_FACILITY, ASK_DATE, ASK_TIME, ASK_CHANGE, AVAILABLE, NO_SLOT,
                 NO_ALTERNATIVE, ASK_CHOICE, RESERVED, ASK_SERVICE_DATE, ASK_SERVICE_DETAIL, SERVICE_READY, SERVICE_SAVED)
CANCEL = re.compile(r"취소|(?:예약|신청)(?:은|는|을|를)?\s*(?:안\s*할|하지\s*[마않]|하고\s*싶지)|그만할")
SERVICE = re.compile(r"이사|청소(?!기)|세탁(?!기)")
SERVICE_REQUEST = re.compile(r"업체|신청|연결|불러|맡겨|예약|부탁")
SERVICE_ONLY = re.compile(
    r"(?:(?:이사|청소|세탁|생활서비스)(?:는|은|을|를|로)?(?:업체)?|업체|연결|신청|예약|부탁|"
    r"좀|불러|맡겨|해|주세요|줘|가능할까요|가능하세요|하고싶어요|이면좋겠어요|이에요|예요|이요|요|로)*"
)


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
        self.kind: str | None = None
        self.resource: str | None = None
        self.detail: str | None = None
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
        if not self.active:
            if SERVICE.search(text) and SERVICE_REQUEST.search(text):
                kind = "service"
            elif is_reservation(text):
                kind = "reservation"
            else:
                return None
        else:
            kind = self.kind
        intake_state, done_state = (
            (SERVICE_INTAKE, SERVICE_DONE) if kind == "service" else (RESERVATION_INTAKE, RESERVATION_DONE)
        )
        if CANCEL.search(text):
            self.reset()
            return ExtensionReply(CANCELED, done_state)
        if home_id is None:
            return ExtensionReply(UNVERIFIED, done_state)
        starting = not self.active
        if starting:
            self.seq += 1
            self.active = True
            self.kind = kind
        answer = text.strip().rstrip(" .!?。？！")
        if self.can_confirm and answer in CONFIRMED:
            return ExtensionReply("", done_state, ExtensionSubmission(
                self.seq, kind, self.resource, self.selected, self.detail,
            ))
        if self.can_confirm and answer in REJECTED:
            self.selected = None
            return ExtensionReply(ASK_CHANGE, intake_state)

        if kind == "service":
            return self._service(answer, now, rewrite)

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

    def _service(self, text: str, now: datetime, rewrite: Callable[[str, str], str | None]) -> ExtensionReply:
        if not self._extract_service(text, now):
            if corrected := rewrite("service", text):
                self._extract_service(corrected, now)
        return self._offer_service(now)

    def _extract_service(self, text: str, now: datetime) -> bool:
        text = re.split(r"말고|아니라", text)[-1].strip()
        text = re.sub(r"^(?:아니요?|아뇨)[,\s]+", "", text)
        day = spoken_date(text, now.astimezone(KST).date())
        service = SERVICE.search(text)
        if service:
            self.resource = service[0]
        if day:
            self.day = day
        content = re.sub(rf"(?:{DAY.pattern})(?:에|으로|로)?", "", text).strip(" ,")
        meaningful = not SERVICE_ONLY.fullmatch(compact(content)) and text not in CONFIRMED | REJECTED
        meaningful = meaningful and bool(re.search(r"[가-힣]{2}", content)) and not re.fullmatch(
            r"(?:(?:잘|아직)\s*)?모르겠어요|몰라요|(?:아|어|그)+", content,
        )
        if meaningful:
            self.detail = content[:200]
        return bool(day or service or meaningful)

    def _offer_service(self, now: datetime) -> ExtensionReply:
        self.selected = None
        if self.day is None or self.day < now.astimezone(KST).date():
            return ExtensionReply(ASK_SERVICE_DATE, SERVICE_INTAKE)
        if self.detail is None:
            return ExtensionReply(ASK_SERVICE_DETAIL, SERVICE_INTAKE)
        self.selected = meeting_time(self.day, 0)
        return ExtensionReply(
            f"{SERVICE_READY} {self.day.month}월 {self.day.day}일에 {self.resource} 요청이에요. "
            f"요청하신 내용은 ‘{self.detail}’입니다. 접수할까요? {BUTTON_CONFIRMATION}",
            SERVICE_CONFIRM,
        )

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
        if self.kind == "service":
            return self._offer_service(now)
        return self._offer(db, home, now)

    def receipt(self, request: ExtensionRequest) -> str:
        if request.kind == "service":
            return f"{SERVICE_SAVED} {FURTHER_HELP}"
        sms = " 문자로도 보내 드릴게요." if request.sms_status == "SIMULATED" else ""
        return f"{RESERVED}{sms} {FURTHER_HELP}"

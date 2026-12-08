from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

DefectType = Literal["누수", "균열", "결로", "들뜸·탈락", "기능 불량", "오염·변색", "기타"]
HazardNearby = Literal["있음", "없음", "모르겠다"]


class Slots(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    location: str | None = None
    symptom: str | None = None
    defect_type: DefectType | None = None
    started_at_raw: str | None = None
    severity: str | None = None
    hazard_nearby: HazardNearby | None = None
    access_note: str | None = None
    visit_preference: str | None = None

    @field_validator(
        "location", "symptom", "started_at_raw", "severity", "access_note", "visit_preference",
    )
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if len(value) > 160 or "\n" in value or "\r" in value:
                raise ValueError("Slot values must be short, single-line statements")
        return value or None

    def missing_fields(self) -> list[str]:
        required = ["location", "symptom", "started_at_raw", "severity"]
        symptom = self.symptom or ""
        if self.defect_type == "누수" or any(
            word in symptom for word in ("누전", "전기", "콘센트", "스파크", "전등", "물이 새", "물 새", "물이 떨어")
        ):
            required.append("hazard_nearby")
        return [
            "started_at" if name == "started_at_raw" else name
            for name in required
            if not getattr(self, name)
        ]

    def merge(self, changes: "Slots") -> "Slots":
        return self.model_copy(update=changes.model_dump(exclude_none=True))

import json
import os

from openai import OpenAI, OpenAIError
from pydantic import BaseModel, Field, ValidationError

from app.dialog.slots import Slots
from app.llm.contracts import AdapterError, DialogState, OUTPUT_TYPES, RecentTurns, TurnAdapter
from app.llm.rules import RuleAdapter

COMMON = (
    "한빛마을 A/S 접수의 발화 분석기다. 입주민이 방금 말한 내용만 슬롯으로 뽑고 "
    "모르는 값은 null로 둔다. 저장, 인계, 안내 사실을 만들지 않는다. "
    "음성 인식 오류가 문맥과 발음상 명확할 때 corrected_text에 바로잡은 현재 발화 전체를 쓴다. "
    "수정할 근거가 부족하거나 그대로 맞으면 null을 반환한다. 사람·세대·대상·증상을 추측하지 않는다. "
    "위험, 부정, 불확실성, 숫자와 발화의 나머지 의미를 보존한다. 이전 발화를 새 발화에 추가하지 않는다. "
    "슬롯과 의도는 보정한 발화에 근거한다. "
    "같은 문장에 위치, 증상, 시점, 정도가 함께 있어도 각각의 슬롯에 기록한다. "
    "symptom에는 어떤 문제가 생겼는지, started_at_raw에는 언제부터인지, "
    "severity에는 얼마나 자주 또는 얼마나 심한지 담는다. 빈도와 양을 모두 말했으면 둘 다 severity에 담는다. "
    "시점과 정도는 입주민 표현을 사용하고 날짜는 계산하지 않는다. "
    "누수·전기 주변에 관해 모른다고 답했을 때만 hazard_nearby를 '모르겠다'로 반환한다."
)
INSTRUCTIONS = {
    DialogState.INTENT: "용건을 분류하고 첫 발화에서 말한 A/S 슬롯을 한 번에 뽑는다.",
    DialogState.AS_INTAKE: (
        "새로 말한 슬롯과 정정한 슬롯만 뽑는다. 같은 문제의 빈도나 양을 덧붙인 경우 severity를 갱신하고 "
        "symptom은 null로 둔다. next_question은 null로 둔다."
    ),
    DialogState.AS_CONFIRM: (
        "다시 읽은 내용에 명시적으로 동의할 때만 yes를 반환한다. "
        "'아니 X 말고 Y' 같은 말은 corrected로 표시하고 정정된 슬롯만 뽑는다."
    ),
}


class ExtensionRewrite(BaseModel):
    corrected_text: str | None = Field(max_length=400)


class OpenAIAdapter:
    uses_llm = True

    def __init__(self, client: OpenAI, model: str, reasoning_effort: str = "") -> None:
        self.client = client
        self.model = model
        self.reasoning_effort = reasoning_effort

    def interpret(
        self, state: DialogState, utterance: str, slots: Slots, recent_turns: RecentTurns,
    ) -> str:
        return self._parse(
            f"{COMMON}\n{INSTRUCTIONS[state]}",
            {"slots": slots.model_dump(exclude_none=True), "recent_turns": recent_turns[-4:], "utterance": utterance},
            OUTPUT_TYPES[state],
            1000,
        ).model_dump_json()

    def correct_extension(self, kind: str, utterance: str) -> str | None:
        return self._parse(
            "한통의 확장 요청에서 명확한 음성 인식 오기만 바로잡는다. "
            "대상, 날짜, 시간, 숫자, 위험, 부정은 그대로 보존하고 새 사실이나 동의를 추측하지 않는다. "
            "근거가 없으면 corrected_text는 null이다.",
            {"kind": kind, "utterance": utterance}, ExtensionRewrite, 240,
        ).corrected_text

    def _parse(self, instructions: str, request: dict, schema: type[BaseModel], max_tokens: int) -> BaseModel:
        try:
            reasoning = {"reasoning": {"effort": self.reasoning_effort}} if self.reasoning_effort else {}
            response = self.client.responses.parse(
                model=self.model,
                instructions=instructions,
                input=json.dumps(request, ensure_ascii=False),
                text_format=schema,
                max_output_tokens=max_tokens,
                store=False,
                **reasoning,
            )
        except (OpenAIError, ValidationError) as exc:
            raise AdapterError("LLM response unavailable") from exc
        if response.status != "completed" or response.output_parsed is None:
            raise AdapterError("LLM response was incomplete or refused")
        return response.output_parsed


def build_adapter(provider: str | None = None) -> TurnAdapter:
    provider = (provider or os.getenv("LLM_PROVIDER", "rule")).strip().lower()
    if provider == "rule":
        return RuleAdapter()
    if provider != "openai":
        raise ValueError("LLM_PROVIDER must be rule or openai")

    key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    reasoning_effort = os.getenv("LLM_REASONING_EFFORT", "").strip().lower()
    if not key or not model:
        raise ValueError("LLM_PROVIDER=openai requires LLM_API_KEY and LLM_MODEL")
    return OpenAIAdapter(OpenAI(api_key=key, max_retries=0, timeout=8), model, reasoning_effort)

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
    "시점에는 요일·아침·저녁·쯤처럼 입주민이 말한 한정어를 보존하고 날짜를 계산하지 않는다. "
    "위치에는 명시한 실물·방향·위아래를 남긴다. 두 번째 발화에서 벽이나 천장을 보충했다면 확인된 방을 유지한다. "
    "앞서 확인한 설비와 현재 발화에 나온 방이 같은 고장이라면 방과 설비를 함께 위치로 기록한다. "
    "정도는 가끔·계속뿐 아니라 범위, 양, 개수, 소리, 젖은 범위, 얼마나 힘을 줘야 하는지도 포함한다. "
    "‘좀 이상하다’ 등 구체적 단서가 없는 말은 정도로 채우지 않는다. "
    "담당자가 읽는 증상과 정도는 간결한 기록체로 적고, 대상·동작·조건·수량과 불확실성은 남긴다. "
    "같은 뜻이라고 판단해도 부정이나 세부 단서를 지우지 않는다. "
    "물기가 맺히거나 표면이 축축하다는 말에는 관찰한 상태를 기록한다. 물이 샌다는 말이 없으면 누수로 단정하지 않는다. "
    "누수·전기 주변에 관해 모른다고 답했을 때만 hazard_nearby를 '모르겠다'로 반환한다."
)
INSTRUCTIONS = {
    DialogState.INTENT: (
        "용건을 분류하고 첫 발화에서 말한 A/S 슬롯을 한 번에 뽑는다. 집 안의 위치·설비 이름만 "
        "머뭇거리며 말한 경우 불편 제보의 시작으로 보고 증상은 비워 둔다."
    ),
    DialogState.AS_INTAKE: (
        "새로 말한 슬롯과 정정한 슬롯만 뽑는다. 같은 문제의 빈도나 양을 덧붙인 경우 severity를 갱신하고 "
        "symptom은 null로 둔다. 직전 질문과 다른 항목을 실제로 말했으면 해당 항목만 기록한다. "
        "정도를 묻고 난 뒤 실제 물리적 영향이나 강도를 설명하면 그 내용을 정도로 기록한다. next_question은 null로 둔다."
        "수량, 변화 범위, 작동 여부를 함께 얘기하면 고장 자체는 symptom에, 고장 때문에 관찰된 수량이나 영향은 severity에 기록한다."
    ),
    DialogState.AS_CONFIRM: (
        "다시 읽은 내용에 명시적으로 동의할 때만 yes를 반환한다. "
        "'아니 X 말고 Y' 같은 말은 corrected로 표시하고 정정된 슬롯만 뽑는다. "
        "같은 문제의 양·범위·지속 시간·특정 조건을 더 설명하면 정도만 갱신한다. "
        "위험 신호가 없거나 다른 설비가 정상이라는 설명을 기존 증상 대신 넣지 않는다."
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

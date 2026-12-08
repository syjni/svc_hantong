import json
import os

from openai import OpenAI, OpenAIError
from pydantic import ValidationError

from app.dialog.slots import Slots
from app.llm.contracts import AdapterError, DialogState, OUTPUT_TYPES, RecentTurns, TurnAdapter
from app.llm.rules import RuleAdapter

COMMON = (
    "한빛마을 A/S 접수의 발화 분석기다. 입주민이 방금 말한 내용만 슬롯으로 뽑고 "
    "모르는 값은 null로 둔다. 저장, 인계, 안내 사실을 만들지 않는다. "
    "시점과 정도는 원문 그대로 쓰고 날짜 계산은 하지 않는다. "
    "누수·전기 주변에 관해 모른다고 답했을 때만 hazard_nearby를 '모르겠다'로 반환한다."
)
INSTRUCTIONS = {
    DialogState.INTENT: "용건을 분류하고 첫 발화에서 말한 A/S 슬롯을 한 번에 뽑는다.",
    DialogState.AS_INTAKE: "새로 말한 슬롯과 정정한 슬롯만 뽑는다. next_question은 null로 둔다.",
    DialogState.AS_CONFIRM: (
        "다시 읽은 내용에 명시적으로 동의할 때만 yes를 반환한다. "
        "'아니 X 말고 Y' 같은 말은 corrected로 표시하고 정정된 슬롯만 뽑는다."
    ),
}


class OpenAIAdapter:
    def __init__(self, client: OpenAI, model: str, reasoning_effort: str = "") -> None:
        self.client = client
        self.model = model
        self.reasoning_effort = reasoning_effort

    def interpret(
        self, state: DialogState, utterance: str, slots: Slots, recent_turns: RecentTurns,
    ) -> str:
        try:
            reasoning = {"reasoning": {"effort": self.reasoning_effort}} if self.reasoning_effort else {}
            response = self.client.responses.parse(
                model=self.model,
                instructions=f"{COMMON}\n{INSTRUCTIONS[state]}",
                input=json.dumps(
                    {
                        "slots": slots.model_dump(exclude_none=True),
                        "recent_turns": recent_turns[-4:],
                        "utterance": utterance,
                    },
                    ensure_ascii=False,
                ),
                text_format=OUTPUT_TYPES[state],
                max_output_tokens=1000,
                store=False,
                **reasoning,
            )
        except (OpenAIError, ValidationError) as exc:
            raise AdapterError("LLM response unavailable") from exc
        if response.status != "completed" or response.output_parsed is None:
            raise AdapterError("LLM response was incomplete or refused")
        return response.output_parsed.model_dump_json()


def build_adapter() -> TurnAdapter:
    provider = os.getenv("LLM_PROVIDER", "rule").strip().lower()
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

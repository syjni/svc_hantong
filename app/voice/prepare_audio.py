from app.dialog.state_machine import FAREWELL, GREETING, LEAK_LOCATION, QUESTIONS
from app.safety.hazards import hazard_rules
from app.safety.privacy import privacy_rules
from app.voice.runtime import OFFER_DECLINED_REPLY
from app.voice.speech import PromptCache, sentences

FILLER = "확인할게요."
TRY_AGAIN = "잘 못 들었어요. 다시 말씀해 주시겠어요?"
INVALID_AUDIO = "음성을 읽지 못했어요. 다시 말씀해 주시겠어요?"


def fixed_sentences() -> set[str]:
    prompts = {
        GREETING, FAREWELL, LEAK_LOCATION, OFFER_DECLINED_REPLY, FILLER, TRY_AGAIN, INVALID_AUDIO,
        "지금 관리사무소로 연결해 드릴게요.", "지금 상담원께 연결해 드릴게요.",
        "이번 요청은 처리가 끝났어요.", "집 안에서 불편한 곳이 있으면 말씀해 주세요.",
        "어느 부분을 고칠까요?", "접수됐어요.", "더 도와드릴 일 있으세요?",
        "문자로도 보내 드릴게요.", "담당자가 확인해서 방문 일정을 알려 드릴게요.",
        "공지를 읽어 드릴게요.", "관리사무소로 연결해 드릴까요?",
        *privacy_rules().messages.model_dump().values(),
        *(question for choices in QUESTIONS.values() for question in choices),
    }
    for rule in hazard_rules():
        prompts.add(rule.message)
        if rule.confirmation:
            prompts.add(rule.confirmation)
    return {sentence for prompt in prompts for sentence in sentences(prompt)}


def main() -> None:
    cache = PromptCache()
    phrases = fixed_sentences()
    for phrase in sorted(phrases):
        cache.prepare(phrase)
    print(f"F1 cache ready: {len(phrases)} sentences")


if __name__ == "__main__":
    main()

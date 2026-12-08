import re

from app.dialog.templates import BUTTON_CONFIRMATION

REQUEST = re.compile(
    r"(?:(?:네|예|아)[,\s]*)?"
    r"(?:다시\s*(?:한\s*번\s*)?(?:말해|말씀해|알려)\s*(?:주세요|줘요|줘)|다시\s*한\s*번|"
    r"뭐라고요?|못\s*알아들었(?:어요|습니다)|안\s*들려요|천천히\s*말해\s*주세요)"
)
SENTENCE_END = re.compile(r"(?<=[.!?。？！])\s+")
SHORT_QUESTIONS = {
    "물이 어디에서 새나요? 욕실, 주방, 베란다처럼 말씀해 주세요.": ("물이 어디에서 새나요?", "어디에서 새나요?"),
    "가까이에 전등이나 콘센트가 있나요?": ("근처에 전등이나 콘센트가 있나요?", "전등이나 콘센트가 있나요?"),
    "오늘 처음 그랬나요, 전부터 그랬나요?": ("오늘 처음인가요, 전부터인가요?", "언제부터였나요?"),
}


def asks_to_repeat(text: str) -> bool:
    return bool(REQUEST.fullmatch(text.strip().rstrip(" .!?。？！…")))


def repeat_prompt(text: str, count: int, *, safety: bool = False) -> str:
    if safety:
        return text.removesuffix(" 지금 관리사무소로 연결해 드릴게요.")
    if text in SHORT_QUESTIONS:
        return SHORT_QUESTIONS[text][min(count - 1, 1)]
    sentences = SENTENCE_END.split(text)
    if text.startswith("안녕하세요, 한빛마을 아파트 생활비서 한통입니다."):
        return "한통이에요. 무엇을 도와드릴까요?" if count == 1 else "무엇을 도와드릴까요?"
    if text.startswith("접수됐어요."):
        return " ".join(sentences[:2] if count == 1 else sentences[1:2]) or sentences[0]
    if sentences[-1] == BUTTON_CONFIRMATION:
        if count == 1:
            return f"{sentences[0]} {' '.join(sentences[-2:])}"
        return f"{sentences[0]} {BUTTON_CONFIRMATION}"
    if sentences[0] == "공지를 읽어 드릴게요." and len(sentences) > 1:
        sentences = sentences[1:]
    if len(sentences) <= 1:
        return sentences[0]
    if sentences[-1].endswith("?"):
        if count == 1 or sentences[-1] == "맞으세요?":
            return f"{sentences[0]} {sentences[-1]}"
        return sentences[-1]
    return " ".join(sentences[:2] if count == 1 else sentences[:1])

import re


START_GREETING = (
    "Здравствуйте! Подскажу наличие и цены товаров, аналоги, информацию из инструкции препарата "
    "или статус вашего заказа и доставки. Напишите, что вас интересует."
)
HANDOFF_MESSAGE = "Передаю ваш вопрос оператору, специалист скоро подключится."


def is_start_command(text: str) -> bool:
    return re.match(r"^/start(?:@[A-Za-z0-9_]+)?(?:\s|$)", text.lstrip(), re.IGNORECASE) is not None


def sanitize_chat_text(text: str) -> str:
    def link(match):
        label, url = match.groups()
        return url if label.strip() == url else f"{label} ({url})"

    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:[-+*]|[0-9]{1,3}[.)])[ \t]+", "", text)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://(?:[^\s()]|\([^\s()]*\))+)\)", link, text)
    text = re.sub(r"(\*\*|__|`)([^\n]+?)\1", r"\2", text)
    # Leave literal punctuation within bare URLs intact.
    parts = re.split(r"(https?://[^\s<>]+)", text)
    for i in range(0, len(parts), 2):
        part = parts[i].replace("**", "").replace("__", "").replace("`", "")
        parts[i] = re.sub(r"(?<!\w)([*_])(?=\S)([^\n]*?\S)\1(?!\w)", r"\2", part)
    return "".join(parts).strip()

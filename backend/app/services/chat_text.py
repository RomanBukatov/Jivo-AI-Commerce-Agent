import re


HANDOFF_MESSAGE = "Передаю ваш вопрос оператору, специалист скоро подключится."
REPLY_LIMIT_MESSAGE = "Чтобы подробнее помочь вам дальше, передаю диалог оператору, специалист скоро подключится."
REPLY_LIMIT_NO_HANDOFF_MESSAGE = (
    "Достигнут лимит автоматических ответов в этом диалоге. "
    "Пожалуйста, дождитесь ответа специалиста или обратитесь по контактам магазина."
)
ATTACHMENT_MESSAGE = "К сожалению, я не могу просматривать фото и файлы, передаю обращение оператору."
OPERATOR_UNAVAILABLE_MESSAGE = (
    "Сейчас все операторы заняты или не в сети. Ваше обращение сохранено, специалист ответит, как только освободится."
)
URL = r"https?://(?:[^\s<>()]|\([^\s()<>]*\))+"


def sanitize_chat_text(text: str) -> str:
    prefix = "\x00URL"
    while prefix in text:
        prefix += "X"
    urls = []

    def protect(url):
        urls.append(url)
        return f"{prefix}{len(urls) - 1}\x00"

    def link(match):
        label, url = match.groups()
        protected = protect(url)
        return protected if label.strip() == url else f"{label} ({protected})"

    text = re.sub(rf"\[([^\]\n]+)\]\(({URL})\)", link, text.replace("\r\n", "\n"))
    text = re.sub(rf"(?P<mark>\*\*|__|`|\*|_)(?P<url>{URL})(?P=mark)(?!\w)|(?P<bare>{URL})",
                  lambda match: protect(match["url"] or match["bare"]), text)
    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:[-+*]|[0-9]{1,3}[.)])[ \t]+", "", text)
    text = re.sub(r"(\*\*|__|`)([^\n]+?)\1", r"\2", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"(?<!\w)([*_])(?=\S)([^\n]*?\S)\1(?!\w)", r"\2", text)
    text = re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", text).strip()
    return re.sub(rf"{re.escape(prefix)}(\d+)\x00", lambda match: urls[int(match[1])], text)

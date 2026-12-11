from llm_cfg import llm_key, model_for
import os
import re
import uuid
from emergentintegrations.llm.chat import ImageContent, LlmChat, UserMessage

PROMPT = ("На скриншоте экрана есть блок субтитров (окно «Живые субтитры» Chrome или субтитры плеера YouTube). "
          "Перепиши ТОЛЬКО текст субтитров дословно, в порядке строк, одной строкой. Ничего не добавляй и не исправляй. "
          "Если субтитров не видно — ответь пустой строкой.")
LAST: dict = {}


async def read_caption(b64: str) -> str:
    chat = LlmChat(api_key=llm_key(), session_id=f"cap-{uuid.uuid4()}", system_message=PROMPT) \
        .with_model(*model_for("gemini", "gemini-2.5-flash"))
    r = await chat.send_message(UserMessage(text="Текст субтитров:", file_contents=[ImageContent(image_base64=b64)]))
    t = " ".join(str(r or "").replace('"', " ").split())
    return "" if len(t) < 2 or re.fullmatch(r"(пусто|нет|none|empty)\.?", t, re.I) else t


def _w(t: str) -> list:
    return re.findall(r"[\wёЁ:]+", t.lower())


def new_part(key, text: str) -> str:
    """Captions scroll: return only the words after the last part already seen on the previous frame."""
    prev, cur = LAST.get(key, []), _w(text)
    if cur:
        LAST[key] = (prev + cur)[-80:] if not prev else cur[-80:]
    if not prev:
        return " ".join(cur)
    for k in range(min(len(prev), len(cur)), 1, -1):
        tail = prev[-k:]
        for j in range(len(cur) - k, -1, -1):
            if cur[j:j + k] == tail:
                return " ".join(cur[j + k:])
    return " ".join(cur)

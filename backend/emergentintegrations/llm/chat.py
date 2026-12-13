import base64
from dataclasses import dataclass
from typing import AsyncIterator, Optional

from openai import AsyncOpenAI, BadRequestError

_NO_TEMP: set = set()


async def _create(client, model: str, **kw):
    """Some models accept only the default temperature; drop it once they reject it."""
    if model not in _NO_TEMP:
        try:
            return await client.chat.completions.create(model=model, temperature=0.1, **kw)
        except BadRequestError as e:
            if "temperature" not in str(e):
                raise
            _NO_TEMP.add(model)
    return await client.chat.completions.create(model=model, **kw)


@dataclass
class UserMessage:
    text: str
    file_contents: Optional[list] = None


@dataclass
class ImageContent:
    image_base64: str
    mime_type: str = "image/png"


@dataclass
class TextDelta:
    content: str


class StreamDone:
    pass


class LlmChat:
    def __init__(self, api_key: str, session_id: str, system_message: str = ""):
        self.api_key = api_key
        self.session_id = session_id
        self.system_message = system_message
        self.provider = "openai"
        self.model = "gpt-4o-mini"

    def with_model(self, provider: str, model: str):
        self.provider = provider
        self.model = model
        return self

    def _openai_content(self, message: UserMessage):
        content = [{"type": "text", "text": message.text}]
        for image in message.file_contents or []:
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{image.mime_type};base64,{image.image_base64}"},
            })
        return content if len(content) > 1 else message.text

    def _openai_messages(self, message: UserMessage):
        messages = []
        if self.system_message:
            messages.append({"role": "system", "content": self.system_message})
        messages.append({"role": "user", "content": self._openai_content(message)})
        return messages

    async def _gemini(self, message: UserMessage) -> str:
        from google import genai
        from google.genai import types

        parts = [types.Part.from_text(text=message.text)]
        for image in message.file_contents or []:
            parts.append(types.Part.from_bytes(data=base64.b64decode(image.image_base64), mime_type=image.mime_type))
        client = genai.Client(api_key=self.api_key)
        response = await client.aio.models.generate_content(
            model=self.model,
            contents=[types.Content(role="user", parts=parts)],
            config=types.GenerateContentConfig(system_instruction=self.system_message or None),
        )
        return response.text or ""

    async def send_message(self, message: UserMessage) -> str:
        if self.provider == "gemini":
            return await self._gemini(message)
        client = AsyncOpenAI(api_key=self.api_key)
        response = await _create(client, self.model, messages=self._openai_messages(message))
        return response.choices[0].message.content or ""

    async def stream_message(self, message: UserMessage) -> AsyncIterator[object]:
        if self.provider == "gemini":
            result = await self.send_message(message)
            if result:
                yield TextDelta(result)
            yield StreamDone()
            return
        client = AsyncOpenAI(api_key=self.api_key)
        stream = await _create(client, self.model, messages=self._openai_messages(message), stream=True)
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield TextDelta(delta)
        yield StreamDone()

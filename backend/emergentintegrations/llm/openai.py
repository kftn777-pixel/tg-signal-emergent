from openai import AsyncOpenAI


class OpenAISpeechToText:
    def __init__(self, api_key: str):
        self.client = AsyncOpenAI(api_key=api_key)

    async def transcribe(self, file, **kwargs):
        return await self.client.audio.transcriptions.create(file=file, **kwargs)

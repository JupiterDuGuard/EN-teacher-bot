"""
Обёртка над OpenRouter (openai SDK совместим через base_url).
Стриминг по умолчанию. Дефолтные max_tokens урезаны.
"""
import os
from typing import AsyncIterator
from dotenv import load_dotenv
from openai import AsyncOpenAI

load_dotenv()

MODEL = "anthropic/claude-3.5-haiku"

client = AsyncOpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=os.getenv("OPENROUTER_API_KEY"),
)


async def ask(messages: list[dict], temperature: float = 0.7, max_tokens: int = 300) -> str:
    """Нестриминговый запрос. Используется только там, где стриминг бессмыслен."""
    response = await client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return response.choices[0].message.content.strip()


async def ask_simple(system: str, user: str, max_tokens: int = 300) -> str:
    return await ask(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
    )


async def ask_stream(messages: list[dict], temperature: float = 0.7, max_tokens: int = 300) -> AsyncIterator[str]:
    """Стриминг кусочками."""
    stream = await client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        stream=True,
    )
    async for event in stream:
        delta = event.choices[0].delta.content
        if delta:
            yield delta


async def ask_simple_stream(system: str, user: str, max_tokens: int = 300) -> AsyncIterator[str]:
    async for chunk in ask_stream(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
    ):
        yield chunk
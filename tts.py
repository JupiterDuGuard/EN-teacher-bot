"""
TTS через Edge TTS (бесплатно). Кэш в БД, обрезка до MAX_LEN.
Логируем ошибки в stdout — иначе в проде не видно, почему молчит.
"""
import os
import io
import logging
import edge_tts
from dotenv import load_dotenv

import db

load_dotenv()

TTS_PROVIDER = os.getenv("TTS_PROVIDER", "edge").lower()
EDGE_VOICE = os.getenv("EDGE_VOICE", "en-US-AriaNeural")
MAX_LEN = 300

log = logging.getLogger(__name__)


async def _edge_tts(text: str, voice: str) -> bytes:
    communicate = edge_tts.Communicate(text, voice)
    buf = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buf.write(chunk["data"])
    return buf.getvalue()


async def _openai_tts(text: str, voice: str) -> bytes:
    raise NotImplementedError("OpenAI TTS не подключён. TTS_PROVIDER=edge.")


async def synthesize(text: str, voice: str | None = None) -> bytes | None:
    if not text or not text.strip():
        return None

    text = text.strip()
    if len(text) > MAX_LEN:
        text = text[:MAX_LEN]

    v = voice or EDGE_VOICE

    try:
        cached = await db.get_tts_cache(text, v)
        if cached:
            return cached
    except Exception as e:
        log.error(f"TTS cache read error: {e}")

    try:
        if TTS_PROVIDER == "edge":
            audio = await _edge_tts(text, v)
        elif TTS_PROVIDER == "openai":
            audio = await _openai_tts(text, v)
        else:
            log.error(f"Unknown TTS_PROVIDER: {TTS_PROVIDER}")
            return None
    except Exception as e:
        log.error(f"TTS synth error ({TTS_PROVIDER}, voice={v}): {e!r}")
        return None

    if not audio:
        log.error("TTS returned empty audio")
        return None

    try:
        await db.save_tts_cache(text, v, audio)
    except Exception as e:
        log.error(f"TTS cache save error: {e}")

    return audio
"""
SQLite через aiosqlite. Один общий коннект (shared) на весь процесс.

Таблицы:
  - users           — уровень пользователя
  - progress        — счётчик прохождений тем грамматики
  - vocab_progress  — SRS-прогресс по словам
  - tts_cache       — кэш сгенерированной озвучки
  - usage_log       — лог LLM-запросов (для rate-limit)
"""
import os
import hashlib
import aiosqlite
from datetime import datetime, timedelta, timezone

from vocab import DECKS, level_allows

DB_PATH = "/data/progress.db" if os.path.isdir("/data") else "progress.db"

# Один коннект на весь процесс. aiosqlite сериализует записи через мьютекс,
# так что для 50 юзеров на одном процессе этого хватит.
_db: aiosqlite.Connection | None = None


async def init_db():
    global _db
    _db = await aiosqlite.connect(DB_PATH)
    # WAL — намного быстрее в чтении при параллельных запросах
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA synchronous=NORMAL")
    await _db.execute("PRAGMA foreign_keys=ON")

    await _db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            level TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS progress (
            user_id INTEGER,
            topic_key TEXT,
            count INTEGER DEFAULT 0,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, topic_key)
        )
    """)
    await _db.execute("""
        CREATE TABLE IF NOT EXISTS vocab_progress (
            user_id INTEGER,
            deck_key TEXT,
            word_idx INTEGER,
            interval_days INTEGER DEFAULT 1,
            ease REAL DEFAULT 2.5,
            next_review TIMESTAMP,
            last_review TIMESTAMP,
            correct_count INTEGER DEFAULT 0,
            wrong_count INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, deck_key, word_idx)
        )
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_vocab_due
        ON vocab_progress (user_id, next_review)
    """)

    await _db.execute("""
        CREATE TABLE IF NOT EXISTS tts_cache (
            text_hash TEXT PRIMARY KEY,
            voice TEXT,
            audio BLOB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    await _db.execute("""
        CREATE TABLE IF NOT EXISTS usage_log (
            user_id INTEGER,
            ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    await _db.execute("""
        CREATE INDEX IF NOT EXISTS idx_usage_user_ts
        ON usage_log (user_id, ts)
    """)

    await _db.commit()


async def close_db():
    global _db
    if _db is not None:
        await _db.close()
        _db = None


# === Уровень пользователя ===

async def get_user_level(user_id: int) -> str | None:
    cursor = await _db.execute("SELECT level FROM users WHERE user_id = ?", (user_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


async def set_user_level(user_id: int, level: str):
    await _db.execute("""
        INSERT INTO users (user_id, level) VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET level = excluded.level
    """, (user_id, level))
    await _db.commit()


# === Прогресс по темам грамматики ===

async def add_completion(user_id: int, topic_key: str):
    await _db.execute("""
        INSERT INTO progress (user_id, topic_key, count)
        VALUES (?, ?, 1)
        ON CONFLICT(user_id, topic_key)
        DO UPDATE SET count = count + 1, last_seen = CURRENT_TIMESTAMP
    """, (user_id, topic_key))
    await _db.commit()


async def get_progress(user_id: int):
    cursor = await _db.execute("""
        SELECT topic_key, count FROM progress
        WHERE user_id = ? ORDER BY count DESC
    """, (user_id,))
    return await cursor.fetchall()


async def get_oldest_topic(user_id: int):
    cursor = await _db.execute("""
        SELECT topic_key FROM progress
        WHERE user_id = ? ORDER BY last_seen ASC LIMIT 1
    """, (user_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


# === Словарь (SRS) ===

async def get_new_word(
    user_id: int, deck_key: str, deck_size: int, user_level: str = "B2"
) -> int | None:
    """
    Ближайшее ещё не изученное слово в колоде, подходящее юзеру по уровню.
    Возвращает word_idx или None если все подходящие слова уже изучены.
    """
    cursor = await _db.execute("""
        SELECT word_idx FROM vocab_progress
        WHERE user_id = ? AND deck_key = ?
    """, (user_id, deck_key))
    seen = {row[0] for row in await cursor.fetchall()}

    deck = DECKS.get(deck_key)
    if not deck:
        return None
    words = deck["words"]
    for i in range(min(deck_size, len(words))):
        if i in seen:
            continue
        if not level_allows(words[i]["level"], user_level):
            continue
        return i
    return None


async def get_due_word(
    user_id: int, user_level: str = "B2"
) -> tuple[str, int] | None:
    """
    Слово, готовое к повторению (next_review <= now).
    Фильтруем по уровню: если юзер «понизился» (теоретически), не подсовываем
    слишком сложные слова, которые он когда-то учил.
    """
    cursor = await _db.execute("""
        SELECT deck_key, word_idx FROM vocab_progress
        WHERE user_id = ? AND next_review <= CURRENT_TIMESTAMP
        ORDER BY next_review ASC
    """, (user_id,))
    rows = await cursor.fetchall()

    for deck_key, word_idx in rows:
        deck = DECKS.get(deck_key)
        if not deck or word_idx >= len(deck["words"]):
            continue
        word_level = deck["words"][word_idx].get("level", "A1")
        if level_allows(word_level, user_level):
            return deck_key, word_idx
    return None


async def update_word_progress(
    user_id: int, deck_key: str, word_idx: int, remembered: bool
):
    cursor = await _db.execute("""
        SELECT interval_days, ease, correct_count, wrong_count
        FROM vocab_progress
        WHERE user_id = ? AND deck_key = ? AND word_idx = ?
    """, (user_id, deck_key, word_idx))
    row = await cursor.fetchone()

    if row is None:
        interval = 1
        ease = 2.5
        correct = 1 if remembered else 0
        wrong = 0 if remembered else 1
        next_review = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=interval)
        await _db.execute("""
            INSERT INTO vocab_progress
            (user_id, deck_key, word_idx, interval_days, ease,
             next_review, last_review, correct_count, wrong_count)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
        """, (user_id, deck_key, word_idx, interval, ease,
              next_review, correct, wrong))
    else:
        interval, ease, correct, wrong = row
        if remembered:
            interval = max(1, int(interval * ease))
            ease = min(2.8, ease + 0.05)
            correct += 1
        else:
            interval = 1
            ease = max(1.3, ease - 0.2)
            wrong += 1
        next_review = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=interval)
        await _db.execute("""
            UPDATE vocab_progress
            SET interval_days = ?, ease = ?, next_review = ?,
                last_review = CURRENT_TIMESTAMP,
                correct_count = ?, wrong_count = ?
            WHERE user_id = ? AND deck_key = ? AND word_idx = ?
        """, (interval, ease, next_review, correct, wrong,
              user_id, deck_key, word_idx))
    await _db.commit()


async def get_vocab_stats(user_id: int) -> dict:
    cursor = await _db.execute("""
        SELECT COUNT(*),
               SUM(CASE WHEN next_review <= CURRENT_TIMESTAMP THEN 1 ELSE 0 END),
               SUM(correct_count),
               SUM(wrong_count)
        FROM vocab_progress WHERE user_id = ?
    """, (user_id,))
    row = await cursor.fetchone()
    return {
        "total": row[0] or 0,
        "due": row[1] or 0,
        "correct": row[2] or 0,
        "wrong": row[3] or 0,
    }


async def get_deck_stats(user_id: int, deck_key: str) -> int:
    cursor = await _db.execute("""
        SELECT COUNT(*) FROM vocab_progress
        WHERE user_id = ? AND deck_key = ?
    """, (user_id, deck_key))
    row = await cursor.fetchone()
    return row[0] or 0


# === Кэш TTS ===

def _hash_text(text: str, voice: str) -> str:
    return hashlib.sha256(f"{voice}::{text}".encode("utf-8")).hexdigest()


async def get_tts_cache(text: str, voice: str) -> bytes | None:
    text_hash = _hash_text(text, voice)
    cursor = await _db.execute(
        "SELECT audio FROM tts_cache WHERE text_hash = ?", (text_hash,)
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def save_tts_cache(text: str, voice: str, audio: bytes):
    text_hash = _hash_text(text, voice)
    await _db.execute("""
        INSERT OR IGNORE INTO tts_cache (text_hash, voice, audio)
        VALUES (?, ?, ?)
    """, (text_hash, voice, audio))
    await _db.commit()


# === Rate-limit ===

async def log_usage(user_id: int):
    await _db.execute("INSERT INTO usage_log (user_id) VALUES (?)", (user_id,))
    await _db.commit()


async def get_usage_counts(user_id: int) -> tuple[int, int]:
    """Возвращает (за последний час, за последние 24 часа)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    hour_ago = now - timedelta(hours=1)
    day_ago = now - timedelta(hours=24)
    cursor = await _db.execute("""
        SELECT
            SUM(CASE WHEN ts >= ? THEN 1 ELSE 0 END),
            SUM(CASE WHEN ts >= ? THEN 1 ELSE 0 END)
        FROM usage_log WHERE user_id = ?
    """, (hour_ago, day_ago, user_id))
    row = await cursor.fetchone()
    return (row[0] or 0, row[1] or 0)


async def cleanup_old_usage():
    """Чистка лога старше 48 часов. Зовём раз при старте."""
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=48)
    await _db.execute("DELETE FROM usage_log WHERE ts < ?", (cutoff,))
    await _db.commit()

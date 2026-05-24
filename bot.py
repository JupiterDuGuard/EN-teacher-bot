import asyncio
import logging
import os
import re

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    CallbackQuery,
    BufferedInputFile,
)
from dotenv import load_dotenv

import texts as T
from lessons import (
    TENSES,
    TALK_SCENARIOS,
    LESSON_THEORY_PROMPT,
    LESSON_EXERCISE_PROMPT,
    LESSON_CHECK_PROMPT,
    FREECHAT_SYSTEM,
)
from quiz import QUIZ, LEVEL_EVAL_PROMPT
from vocab import DECKS, get_word, deck_size
from ai import ask, ask_simple, ask_stream, ask_simple_stream
from tts import synthesize
import db

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
# FSM в памяти — поднимется быстро, для 50 юзеров достаточно. При рестарте
# незавершённые уроки потеряются — но это норма; данные о прогрессе хранятся в БД.
dp = Dispatcher(storage=MemoryStorage())

# Лимиты LLM-запросов
RATE_LIMIT_PER_HOUR = 30
RATE_LIMIT_PER_DAY = 100


# === Middleware для rate-limit ===
# Срабатывает на каждом message/callback, проверяет лимит ТОЛЬКО для тех
# хендлеров, которые сами вызовут LLM. Поэтому фактически счётчик инкрементим
# не тут, а в самих хендлерах через ai_guard().

async def ai_guard(user_id: int) -> str | None:
    """
    Проверяет лимит перед LLM-вызовом.
    Возвращает None если ок, либо текст ошибки.
    """
    hour, day = await db.get_usage_counts(user_id)
    if day >= RATE_LIMIT_PER_DAY:
        return T.RATE_LIMIT_DAY
    if hour >= RATE_LIMIT_PER_HOUR:
        return T.RATE_LIMIT_HOUR
    await db.log_usage(user_id)
    return None


# === СОСТОЯНИЯ FSM ===
class S(StatesGroup):
    onboarding = State()
    pick_level = State()
    quiz = State()
    quiz_free = State()
    lesson = State()
    freechat = State()
    talk = State()
    vocab = State()


# === ХЕЛПЕР: стриминг ответа в сообщение ===
async def stream_to_message(message: Message, stream, parse_mode: str | None = None) -> str:
    sent = await message.answer("⏳")
    full = ""
    buffer_since_edit = 0
    last_edit_ts = asyncio.get_event_loop().time()

    async for chunk in stream:
        full += chunk
        buffer_since_edit += len(chunk)
        now = asyncio.get_event_loop().time()
        if buffer_since_edit >= 40 and (now - last_edit_ts) >= 0.7:
            try:
                await sent.edit_text(full, parse_mode=parse_mode)
                buffer_since_edit = 0
                last_edit_ts = now
            except TelegramBadRequest:
                pass

    if full:
        try:
            await sent.edit_text(full, parse_mode=parse_mode)
        except TelegramBadRequest:
            pass
    else:
        try:
            await sent.edit_text(T.ERROR_AI)
        except TelegramBadRequest:
            pass
    return full


# === КЛАВИАТУРЫ ===

def main_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=T.BTN_TENSES), KeyboardButton(text=T.BTN_VOCAB)],
            [KeyboardButton(text=T.BTN_TALK), KeyboardButton(text=T.BTN_FREECHAT)],
            [KeyboardButton(text=T.BTN_REVIEW), KeyboardButton(text=T.BTN_PROGRESS)],
            [KeyboardButton(text=T.BTN_RETAKE)],
        ],
        resize_keyboard=True,
    )


def stop_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=T.BTN_STOP)]],
        resize_keyboard=True,
    )


def onboarding_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=T.BTN_TAKE_TEST)],
            [KeyboardButton(text=T.BTN_PICK_LEVEL)],
        ],
        resize_keyboard=True,
    )


def level_pick_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=T.BTN_LEVEL_A1), KeyboardButton(text=T.BTN_LEVEL_A2)],
            [KeyboardButton(text=T.BTN_LEVEL_B1), KeyboardButton(text=T.BTN_LEVEL_B2)],
        ],
        resize_keyboard=True,
    )


def tenses_kb() -> InlineKeyboardMarkup:
    rows = []
    items = list(TENSES.items())
    for i in range(0, len(items), 2):
        row = [
            InlineKeyboardButton(text=v["title"], callback_data=f"tense_{k}")
            for k, v in items[i:i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def talk_kb() -> InlineKeyboardMarkup:
    rows = []
    items = list(TALK_SCENARIOS.items())
    for i in range(0, len(items), 2):
        row = [
            InlineKeyboardButton(text=v["title"], callback_data=f"talk_{k}")
            for k, v in items[i:i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def vocab_menu_kb(due_count: int) -> InlineKeyboardMarkup:
    review_text = (
        T.BTN_REVIEW_WORDS.format(count=due_count) if due_count > 0
        else T.BTN_REVIEW_WORDS_EMPTY
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=T.BTN_LEARN_NEW, callback_data="vocab_new")],
            [InlineKeyboardButton(text=review_text, callback_data="vocab_review")],
            [InlineKeyboardButton(text=T.BTN_MY_VOCAB, callback_data="vocab_stats")],
        ]
    )


def deck_pick_kb() -> InlineKeyboardMarkup:
    rows = []
    for k, v in DECKS.items():
        rows.append([InlineKeyboardButton(text=v["title"], callback_data=f"deck_{k}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=T.BTN_LISTEN, callback_data="tts_word"),
                InlineKeyboardButton(text=T.BTN_SHOW_ANSWER, callback_data="vocab_show"),
            ],
        ]
    )


def card_answer_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=T.BTN_LISTEN, callback_data="tts_word"),
                InlineKeyboardButton(text=T.BTN_LISTEN_EXAMPLE, callback_data="tts_example"),
            ],
            [
                InlineKeyboardButton(text=T.BTN_REMEMBER, callback_data="vocab_yes"),
                InlineKeyboardButton(text=T.BTN_FORGOT, callback_data="vocab_no"),
            ],
        ]
    )


# === /start ===

@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    level = await db.get_user_level(message.from_user.id)
    if level is None:
        await state.set_state(S.onboarding)
        await message.answer(T.ONBOARDING_INTRO, reply_markup=onboarding_kb())
    else:
        await message.answer(
            f"{T.WELCOME}\n\n{T.LEVEL_LINE.format(level=level)}",
            parse_mode="HTML",
            reply_markup=main_kb(),
        )


@dp.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext):
    await state.clear()
    level = await db.get_user_level(message.from_user.id) or "—"
    await message.answer(
        f"{T.WELCOME}\n\n{T.LEVEL_LINE.format(level=level)}",
        parse_mode="HTML",
        reply_markup=main_kb(),
    )


# === Кнопка "Закончить" ===

@dp.message(F.text == T.BTN_STOP)
async def stop_mode(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(T.FREECHAT_END, reply_markup=main_kb())


# === ОНБОРДИНГ ===

@dp.message(S.onboarding, F.text == T.BTN_TAKE_TEST)
async def onboarding_take_test(message: Message, state: FSMContext):
    await state.set_state(S.quiz)
    await state.update_data(n=0, answers=[])
    await send_quiz_question(message, 0)


@dp.message(S.onboarding, F.text == T.BTN_PICK_LEVEL)
async def onboarding_pick_level(message: Message, state: FSMContext):
    await state.set_state(S.pick_level)
    await message.answer(T.LEVEL_PICK_INTRO, reply_markup=level_pick_kb())


LEVEL_BUTTONS = {
    T.BTN_LEVEL_A1: "A1",
    T.BTN_LEVEL_A2: "A2",
    T.BTN_LEVEL_B1: "B1",
    T.BTN_LEVEL_B2: "B2",
}


@dp.message(S.pick_level, F.text.in_(LEVEL_BUTTONS.keys()))
async def set_level_manual(message: Message, state: FSMContext):
    level = LEVEL_BUTTONS[message.text]
    await db.set_user_level(message.from_user.id, level)
    await state.clear()
    await message.answer(
        T.LEVEL_SET_MANUAL.format(level=level),
        parse_mode="HTML",
        reply_markup=main_kb(),
    )


# === ТЕСТ ===

async def send_quiz_question(message: Message, n: int):
    q = QUIZ[n]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=opt, callback_data=f"quiz_{n}_{i}")]
            for i, opt in enumerate(q["options"])
        ]
    )
    await message.answer(
        T.QUIZ_QUESTION.format(n=n + 1, total=len(QUIZ), question=q["q"]),
        reply_markup=kb,
    )


@dp.callback_query(S.quiz, F.data.startswith("quiz_"))
async def handle_quiz_answer(callback: CallbackQuery, state: FSMContext):
    _, n_str, i_str = callback.data.split("_")
    n, i = int(n_str), int(i_str)
    chosen = QUIZ[n]["options"][i]
    correct_answer = QUIZ[n]["correct"]
    is_correct = chosen == correct_answer
    explain = QUIZ[n].get("explain", "")

    data = await state.get_data()
    answers = data["answers"]
    answers.append({"level": QUIZ[n]["level"], "correct": is_correct})
    await state.update_data(answers=answers)

    if is_correct:
        feedback = f"Твой ответ: <b>{chosen}</b> — ✅ верно\n\n💡 {explain}"
    else:
        feedback = (
            f"Твой ответ: <b>{chosen}</b> — ❌\n"
            f"Правильно: <b>{correct_answer}</b>\n\n"
            f"💡 {explain}"
        )

    try:
        await callback.message.edit_text(
            f"{callback.message.text}\n\n{feedback}",
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        pass
    await callback.answer()

    next_n = n + 1
    if next_n < len(QUIZ):
        await state.update_data(n=next_n)
        await send_quiz_question(callback.message, next_n)
    else:
        await state.set_state(S.quiz_free)
        await callback.message.answer(T.QUIZ_OPEN, reply_markup=stop_kb())


@dp.message(S.quiz_free)
async def handle_quiz_free(message: Message, state: FSMContext):
    if message.text == T.BTN_STOP:
        await state.clear()
        await message.answer("Тест прерван.", reply_markup=main_kb())
        return

    guard = await ai_guard(message.from_user.id)
    if guard:
        await message.answer(guard)
        return

    data = await state.get_data()
    answers = data["answers"]
    score = sum(1 for a in answers if a["correct"])
    breakdown = ", ".join(
        f"{a['level']}: {'✓' if a['correct'] else '✗'}" for a in answers
    )

    await message.answer(T.QUIZ_ANALYZING)
    try:
        result = await ask_simple(
            system="You are an English level evaluator.",
            user=LEVEL_EVAL_PROMPT.format(
                score=score, total=len(QUIZ), breakdown=breakdown, free_text=message.text
            ),
            max_tokens=250,
        )
    except Exception as e:
        logging.error(f"LLM error during level eval: {e}")
        result = "LEVEL: A2\nCOMMENT: Не удалось проанализировать, поставил A2."

    level_match = re.search(r"LEVEL:\s*(A1|A2|B1|B2)", result, re.IGNORECASE)
    comment_match = re.search(r"COMMENT:\s*(.+)", result, re.IGNORECASE | re.DOTALL)
    level = level_match.group(1).upper() if level_match else "A2"
    comment = comment_match.group(1).strip() if comment_match else "Хорошее начало!"

    await db.set_user_level(message.from_user.id, level)
    await state.clear()
    await message.answer(
        T.QUIZ_RESULT.format(level=level, comment=comment),
        parse_mode="HTML",
        reply_markup=main_kb(),
    )


@dp.message(F.text == T.BTN_RETAKE)
async def retake_quiz(message: Message, state: FSMContext):
    await state.set_state(S.onboarding)
    await message.answer(T.ONBOARDING_INTRO, reply_markup=onboarding_kb())


# === ВРЕМЕНА ===

@dp.message(F.text == T.BTN_TENSES)
async def show_tenses(message: Message):
    await message.answer(T.TENSES_MENU, reply_markup=tenses_kb())


@dp.callback_query(F.data.startswith("tense_"))
async def start_lesson(callback: CallbackQuery, state: FSMContext):
    topic_key = callback.data.replace("tense_", "")
    topic = TENSES[topic_key]
    user_id = callback.from_user.id
    level = await db.get_user_level(user_id) or "A2"
    await callback.answer()

    guard = await ai_guard(user_id)
    if guard:
        await callback.message.answer(guard, reply_markup=main_kb())
        return

    # Параллельно: стрим теории + генерация первого упражнения
    exercise_task = asyncio.create_task(
        ask_simple(
            system="You are an English teacher creating exercises.",
            user=LESSON_EXERCISE_PROMPT.format(n=1, topic=topic["prompt_topic"], level=level),
            max_tokens=200,
        )
    )

    try:
        await callback.message.answer(f"📖 <b>{topic['title']}</b>", parse_mode="HTML")
        stream = ask_simple_stream(
            system="You are a helpful English teacher.",
            user=LESSON_THEORY_PROMPT.format(topic=topic["prompt_topic"], level=level),
            max_tokens=300,
        )
        await stream_to_message(callback.message, stream)
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await callback.message.answer(T.ERROR_AI, reply_markup=main_kb())
        exercise_task.cancel()
        return

    try:
        raw = await exercise_task
    except Exception as e:
        logging.error(f"LLM error (parallel exercise): {e}")
        await callback.message.answer(T.ERROR_AI, reply_markup=main_kb())
        return

    task_text, correct = _parse_exercise(raw)
    await state.set_state(S.lesson)
    await state.update_data(
        topic_key=topic_key, n=1, level=level,
        task=task_text, correct=correct,
    )
    await callback.message.answer(
        T.EXERCISE.format(n=1, task=task_text),
        reply_markup=stop_kb(),
    )


async def send_exercise(message: Message, topic: dict, n: int, level: str, state: FSMContext):
    try:
        raw = await ask_simple(
            system="You are an English teacher creating exercises.",
            user=LESSON_EXERCISE_PROMPT.format(n=n, topic=topic["prompt_topic"], level=level),
            max_tokens=200,
        )
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await message.answer(T.ERROR_AI, reply_markup=main_kb())
        return

    task, correct = _parse_exercise(raw)
    await state.update_data(task=task, correct=correct)
    await message.answer(T.EXERCISE.format(n=n, task=task), reply_markup=stop_kb())


def _parse_exercise(raw: str) -> tuple[str, str]:
    """Парсим TASK/ANSWER из ответа модели. Если не нашли — fallback на сырой текст."""
    task, correct = raw.strip(), ""
    m_task = re.search(r"TASK:\s*(.+?)(?:\n\s*ANSWER:|$)", raw, re.IGNORECASE | re.DOTALL)
    m_ans = re.search(r"ANSWER:\s*(.+)", raw, re.IGNORECASE | re.DOTALL)
    if m_task:
        task = m_task.group(1).strip()
    if m_ans:
        correct = m_ans.group(1).strip().splitlines()[0].strip()
    return task, correct


@dp.message(S.lesson)
async def handle_lesson_answer(message: Message, state: FSMContext):
    if message.text == T.BTN_STOP:
        await state.clear()
        await message.answer(T.FREECHAT_END, reply_markup=main_kb())
        return

    guard = await ai_guard(message.from_user.id)
    if guard:
        await message.answer(guard)
        return

    data = await state.get_data()
    topic_key = data["topic_key"]
    n = data["n"]
    level = data.get("level", "A2")
    topic = TENSES[topic_key]
    task = data.get("task", "")
    correct = data.get("correct", "")

    try:
        stream = ask_simple_stream(
            system="You are an English teacher checking answers.",
            user=LESSON_CHECK_PROMPT.format(
                topic=topic["prompt_topic"], level=level,
                task=task, correct=correct, answer=message.text,
            ),
            max_tokens=200,
        )
        await stream_to_message(message, stream, parse_mode="HTML")
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await message.answer(T.ERROR_AI)
        return

    if n < 3:
        await state.update_data(n=n + 1)
        await send_exercise(message, topic, n + 1, level, state)
    else:
        await db.add_completion(message.from_user.id, topic_key)
        await state.clear()
        await message.answer(T.LESSON_DONE, reply_markup=main_kb())


# === РАЗГОВОР ===

@dp.message(F.text == T.BTN_TALK)
async def show_talk(message: Message):
    await message.answer(T.TALK_MENU, reply_markup=talk_kb())


@dp.callback_query(F.data.startswith("talk_"))
async def start_talk(callback: CallbackQuery, state: FSMContext):
    scenario_key = callback.data.replace("talk_", "")
    scenario = TALK_SCENARIOS[scenario_key]
    level = await db.get_user_level(callback.from_user.id) or "A2"
    await callback.answer()

    guard = await ai_guard(callback.from_user.id)
    if guard:
        await callback.message.answer(guard, reply_markup=main_kb())
        return

    system_prompt = f"{scenario['system']} Adapt your English to CEFR level {level}."

    await state.set_state(S.talk)
    history = [{"role": "system", "content": system_prompt}]
    await callback.message.answer(
        T.TALK_START.format(scenario=scenario["title"]),
        parse_mode="HTML",
        reply_markup=stop_kb(),
    )

    history_with_kick = history + [
        {"role": "user", "content": "[Start the conversation now with your first line.]"}
    ]
    try:
        stream = ask_stream(history_with_kick, max_tokens=200)
        reply = await stream_to_message(callback.message, stream)
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await callback.message.answer(T.ERROR_AI, reply_markup=main_kb())
        await state.clear()
        return

    history.append({"role": "assistant", "content": reply})
    await state.update_data(history=history)


@dp.message(S.talk)
async def handle_talk(message: Message, state: FSMContext):
    if message.text == T.BTN_STOP:
        await state.clear()
        await message.answer(T.FREECHAT_END, reply_markup=main_kb())
        return

    guard = await ai_guard(message.from_user.id)
    if guard:
        await message.answer(guard)
        return

    data = await state.get_data()
    history = data["history"]
    history.append({"role": "user", "content": message.text})

    try:
        stream = ask_stream(history, max_tokens=200)
        reply = await stream_to_message(message, stream)
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await message.answer(T.ERROR_AI)
        return

    history.append({"role": "assistant", "content": reply})
    if len(history) > 21:
        history = [history[0]] + history[-20:]
    await state.update_data(history=history)


# === СВОБОДНЫЙ ЧАТ ===

@dp.message(F.text == T.BTN_FREECHAT)
async def start_freechat(message: Message, state: FSMContext):
    level = await db.get_user_level(message.from_user.id) or "A2"
    system = FREECHAT_SYSTEM.format(level=level)
    await state.set_state(S.freechat)
    await state.update_data(history=[{"role": "system", "content": system}])
    await message.answer(T.FREECHAT_START, reply_markup=stop_kb())


@dp.message(S.freechat)
async def handle_freechat(message: Message, state: FSMContext):
    if message.text == T.BTN_STOP:
        await state.clear()
        await message.answer(T.FREECHAT_END, reply_markup=main_kb())
        return

    guard = await ai_guard(message.from_user.id)
    if guard:
        await message.answer(guard)
        return

    data = await state.get_data()
    history = data["history"]
    history.append({"role": "user", "content": message.text})

    try:
        stream = ask_stream(history, max_tokens=200)
        reply = await stream_to_message(message, stream)
    except Exception as e:
        logging.error(f"LLM error: {e}")
        await message.answer(T.ERROR_AI)
        return

    history.append({"role": "assistant", "content": reply})
    if len(history) > 21:
        history = [history[0]] + history[-20:]
    await state.update_data(history=history)


# === ПОВТОРЕНИЕ ===

@dp.message(F.text == T.BTN_REVIEW)
async def start_review(message: Message, state: FSMContext):
    topic_key = await db.get_oldest_topic(message.from_user.id)
    if topic_key is None or topic_key not in TENSES:
        await message.answer(T.REVIEW_EMPTY)
        return

    guard = await ai_guard(message.from_user.id)
    if guard:
        await message.answer(guard)
        return

    topic = TENSES[topic_key]
    level = await db.get_user_level(message.from_user.id) or "A2"
    await message.answer(T.REVIEW_PICKED.format(topic=topic["title"]), parse_mode="HTML")
    await state.set_state(S.lesson)
    await state.update_data(topic_key=topic_key, n=1, level=level)
    await send_exercise(message, topic, 1, level, state)


# === ПРОГРЕСС ===

@dp.message(F.text == T.BTN_PROGRESS)
async def show_progress(message: Message):
    level = await db.get_user_level(message.from_user.id) or "—"
    rows = await db.get_progress(message.from_user.id)
    vocab_stats = await db.get_vocab_stats(message.from_user.id)

    lines = [T.PROGRESS_HEADER, "", T.LEVEL_LINE.format(level=level), ""]
    if not rows:
        lines.append(T.PROGRESS_EMPTY)
    else:
        lines.append("<b>Грамматика:</b>")
        for topic_key, count in rows:
            title = TENSES.get(topic_key, {}).get("title", topic_key)
            lines.append(T.PROGRESS_LINE.format(topic=title, count=count))
    if vocab_stats["total"] > 0:
        lines.append("")
        lines.append(f"<b>Словарь:</b> изучено {vocab_stats['total']} слов, "
                     f"на повторении {vocab_stats['due']}")
    await message.answer("\n".join(lines), parse_mode="HTML")


# === СЛОВАРЬ ===

@dp.message(F.text == T.BTN_VOCAB)
async def show_vocab_menu(message: Message, state: FSMContext):
    await state.clear()
    stats = await db.get_vocab_stats(message.from_user.id)
    user_level = await db.get_user_level(message.from_user.id) or "A2"
    text = T.VOCAB_MENU_TITLE + f"\n\nТвой уровень: <b>{user_level}</b> — показываю слова до этого уровня."
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=vocab_menu_kb(stats["due"]),
    )


@dp.callback_query(F.data == "vocab_new")
async def vocab_pick_deck(callback: CallbackQuery):
    await callback.answer()
    await callback.message.answer(T.VOCAB_PICK_DECK, reply_markup=deck_pick_kb())


@dp.callback_query(F.data.startswith("deck_"))
async def vocab_start_deck(callback: CallbackQuery, state: FSMContext):
    deck_key = callback.data.replace("deck_", "")
    if deck_key not in DECKS:
        await callback.answer("Колода не найдена.", show_alert=True)
        return

    await callback.answer()
    user_level = await db.get_user_level(callback.from_user.id) or "A2"
    word_idx = await db.get_new_word(
        callback.from_user.id, deck_key, deck_size(deck_key), user_level
    )
    if word_idx is None:
        await callback.message.answer(T.VOCAB_NO_NEW)
        return

    await state.set_state(S.vocab)
    await state.update_data(deck_key=deck_key, word_idx=word_idx, mode="new")
    await callback.message.answer(T.VOCAB_DECK_INTRO, parse_mode="HTML")
    await show_card_prompt(callback.message, deck_key, word_idx)

@dp.callback_query(F.data == "vocab_review")
async def vocab_start_review(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    user_level = await db.get_user_level(callback.from_user.id) or "A2"
    due = await db.get_due_word(callback.from_user.id, user_level)
    if due is None:
        await callback.message.answer(T.VOCAB_NO_DUE)
        return

    deck_key, word_idx = due
    await state.set_state(S.vocab)
    await state.update_data(deck_key=deck_key, word_idx=word_idx, mode="review")
    await callback.message.answer(T.VOCAB_DECK_INTRO, parse_mode="HTML")
    await show_card_prompt(callback.message, deck_key, word_idx)


@dp.callback_query(F.data == "vocab_stats")
async def vocab_stats_cb(callback: CallbackQuery):
    await callback.answer()
    stats = await db.get_vocab_stats(callback.from_user.id)
    if stats["total"] == 0:
        await callback.message.answer(T.VOCAB_NO_WORDS_YET)
        return
    await callback.message.answer(T.VOCAB_STATS.format(**stats), parse_mode="HTML")


async def show_card_prompt(message: Message, deck_key: str, word_idx: int):
    word = get_word(deck_key, word_idx)
    if not word:
        await message.answer("Ошибка: слово не найдено.")
        return
    await message.answer(
        T.VOCAB_CARD_PROMPT.format(word=word["en"]),
        parse_mode="HTML",
        reply_markup=card_prompt_kb(),
    )


@dp.callback_query(S.vocab, F.data == "vocab_show")
async def vocab_show_answer(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    word = get_word(data.get("deck_key"), data.get("word_idx"))
    if not word:
        return
    try:
        await callback.message.edit_text(
            T.VOCAB_CARD_ANSWER.format(
                word=word["en"], ru=word["ru"], example=word["example"]
            ),
            parse_mode="HTML",
            reply_markup=card_answer_kb(),
        )
    except TelegramBadRequest:
        pass


# === Озвучка карточки ===

@dp.callback_query(S.vocab, F.data.in_({"tts_word", "tts_example"}))
async def vocab_tts(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    word = get_word(data.get("deck_key"), data.get("word_idx"))
    if not word:
        await callback.answer()
        return

    text = word["en"] if callback.data == "tts_word" else word["example"]
    await callback.answer("🔊 Готовлю озвучку...")
    audio = await synthesize(text)
    if not audio:
        try:
            await callback.message.answer(T.ERROR_TTS)
        except TelegramBadRequest:
            pass
        return
    try:
        await callback.message.answer_voice(
            BufferedInputFile(audio, filename="word.mp3"),
        )
    except TelegramBadRequest as e:
        logging.error(f"TTS send error: {e}")
        await callback.message.answer(T.ERROR_TTS)


@dp.callback_query(S.vocab, F.data.in_({"vocab_yes", "vocab_no"}))
async def vocab_grade(callback: CallbackQuery, state: FSMContext):
    remembered = callback.data == "vocab_yes"
    await callback.answer()

    data = await state.get_data()
    deck_key = data.get("deck_key")
    word_idx = data.get("word_idx")
    mode = data.get("mode", "new")

    await db.update_word_progress(
        callback.from_user.id, deck_key, word_idx, remembered
    )

    if remembered:
        await callback.message.answer(T.VOCAB_CORRECT)
    else:
        await callback.message.answer(T.VOCAB_WRONG)

    user_level = await db.get_user_level(callback.from_user.id) or "A2"

    if mode == "new":
        next_idx = await db.get_new_word(
            callback.from_user.id, deck_key, deck_size(deck_key), user_level
        )
        if next_idx is None:
            await state.clear()
            await callback.message.answer(
                "🎉 Колода пройдена! Возвращаемся в меню.",
                reply_markup=main_kb(),
            )
            return
        await state.update_data(word_idx=next_idx)
        await show_card_prompt(callback.message, deck_key, next_idx)
    else:
        due = await db.get_due_word(callback.from_user.id, user_level)
        if due is None:
            await state.clear()
            await callback.message.answer(
                "🎉 Все слова на повторении пройдены!",
                reply_markup=main_kb(),
            )
            return
        new_deck_key, new_word_idx = due
        await state.update_data(deck_key=new_deck_key, word_idx=new_word_idx)
        await show_card_prompt(callback.message, new_deck_key, new_word_idx)


# === FALLBACK ===

@dp.message(F.text)
async def fallback(message: Message, state: FSMContext):
    current = await state.get_state()
    if current is not None:
        return
    await message.answer(
        "Я не понял команду. Используй меню снизу или /menu.",
        reply_markup=main_kb(),
    )


# === ЗАПУСК ===

async def main():
    await db.init_db()
    await db.cleanup_old_usage()
    print("Бот тренера запускается...")
    try:
        await dp.start_polling(bot)
    finally:
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())
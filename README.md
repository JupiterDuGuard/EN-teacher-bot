# English Coach Bot

Публичный Telegram-бот тренера по английскому. Юзер проходит мини-тест, бот определяет уровень (A1/A2/B1/B2) и подстраивает уроки. LLM (Claude Haiku через OpenRouter) генерирует теорию, упражнения и ведёт диалоги. Edge TTS озвучивает карточки слов бесплатно.

## Структура

```
bot.py            — точка входа, все хендлеры
texts.py          — статичные тексты интерфейса
lessons.py        — каталог тем + промпты для LLM
quiz.py           — вопросы теста на уровень
vocab.py          — 10 колод, ~715 слов
ai.py             — обёртка над OpenRouter (стриминг по умолчанию)
tts.py            — Edge TTS (+ заглушка OpenAI)
db.py             — SQLite через aiosqlite, shared-коннект, TTS-кэш, rate-limit
requirements.txt  — зависимости
Dockerfile        — для Fly.io
fly.toml          — конфиг Fly.io (512 MB, fra)
.env.example      — шаблон переменных окружения
```

## Локально

```bash
pip install -r requirements.txt
cp .env.example .env
# заполни .env: BOT_TOKEN, OPENROUTER_API_KEY (опц.: TTS_PROVIDER)
python bot.py
```

- `BOT_TOKEN` — у `@BotFather` → `/mybots` → `API Token`
- `OPENROUTER_API_KEY` — на https://openrouter.ai/keys
- `TTS_PROVIDER` — `edge` (по умолчанию). `openai` пока заглушка.
- `EDGE_VOICE` — голос Edge TTS (по умолчанию `en-US-AriaNeural`)

## Деплой на Fly.io

Если приложение уже было:

```bash
fly deploy
fly scale memory 512   # один раз
```

Если с нуля:

```bash
fly launch --no-deploy
# имя — en-teacher-bot, region — fra, без БД/Redis/Sentry
fly volumes create bot_data --region fra --size 1
fly secrets set BOT_TOKEN=...
fly secrets set OPENROUTER_API_KEY=...
fly deploy
fly scale memory 512
```

Логи: `fly logs`. Должно быть `Бот тренера запускается...` и дальше тишина (polling работает).

## Что внутри

- **Онбординг:** при первом `/start` юзер выбирает — тест или указать уровень вручную.
- **Времена:** 6 тем. Теория стримом + 3 упражнения. Проверка тоже стримом — это снимает задержки.
- **Разговор:** 4 ролевых сценария. Бот ведёт диалог по сценарию и правит ошибки.
- **Свободный чат:** обычный диалог с мягкой коррекцией.
- **Словарь:** 10 колод (basic, food, travel, seo, home, social, it, work, health, shopping), ~715 слов. SRS: правильно → ×ease, неправильно → 1 день.
- **Озвучка:** Edge TTS, кэш в SQLite — каждое слово/пример рендерится один раз на всех юзеров.
- **Лимиты:** 30 LLM-запросов в час, 100 в сутки на юзера.
- **Прогресс:** уровень + пройденные темы + статистика по словарю.

## TTS-абстракция

Сейчас активен `edge`. Для будущего переключения на OpenAI TTS:

1. В `.env` → `TTS_PROVIDER=openai` + `OPENAI_API_KEY=...`
2. В `tts.py` реализовать `_openai_tts()` через `openai` SDK
3. Перезалить — кэш остаётся

## Стоимость

- **Fly.io:** free-tier (512 MB), до 3 машин в аккаунте бесплатно.
- **Edge TTS:** $0.
- **OpenRouter:** Claude Haiku ~$0.80/1M input, ~$4/1M output. На 50 активных юзеров с лимитами — $5-10/мес.
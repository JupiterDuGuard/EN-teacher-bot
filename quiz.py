"""
Тест на определение уровня. 12 вопросов с вариантами + 1 открытый.
Покрытие: A1 (3) → A2 (3) → B1 (3) → B2 (3).
Финальный уровень определяет LLM по результатам и тексту.
"""

QUIZ = [
    # === A1 ===
    {
        "q": "She ___ coffee every morning.",
        "options": ["drinks", "drink", "is drinking", "drank"],
        "correct": "drinks",
        "level": "A1",
        "explain": (
            "Present Simple для регулярных действий ('every morning' = сигнал).\n"
            "У He/She/It добавляется -s: she drink<b>s</b>."
        ),
    },
    {
        "q": "There ___ a cat on the chair.",
        "options": ["is", "are", "have", "be"],
        "correct": "is",
        "level": "A1",
        "explain": (
            "There is — конструкция 'есть/находится' для единственного числа.\n"
            "There are — для множественного: there are cats."
        ),
    },
    {
        "q": "I ___ from Belarus.",
        "options": ["am", "is", "are", "be"],
        "correct": "am",
        "level": "A1",
        "explain": (
            "Глагол be в Present Simple меняется по лицам:\n"
            "I <b>am</b>, you <b>are</b>, he/she/it <b>is</b>, we/they <b>are</b>."
        ),
    },
    # === A2 ===
    {
        "q": "I ___ to London last summer.",
        "options": ["went", "go", "have gone", "was going"],
        "correct": "went",
        "level": "A2",
        "explain": (
            "Past Simple для законченного действия в прошлом ('last summer' = сигнал).\n"
            "Go — неправильный глагол: go → went → gone."
        ),
    },
    {
        "q": "Look! It ___ right now.",
        "options": ["is raining", "rains", "rained", "has rained"],
        "correct": "is raining",
        "level": "A2",
        "explain": (
            "Present Continuous для действия прямо сейчас ('right now', 'Look!' = сигналы).\n"
            "Формула: is/are/am + V-ing."
        ),
    },
    {
        "q": "She is ___ than her brother.",
        "options": ["taller", "more tall", "tallest", "the tallest"],
        "correct": "taller",
        "level": "A2",
        "explain": (
            "Сравнительная степень коротких прилагательных: + -er.\n"
            "tall → taller, big → bigger, fast → faster."
        ),
    },
    # === B1 ===
    {
        "q": "I ___ never ___ to Japan.",
        "options": ["have / been", "am / being", "was / been", "did / be"],
        "correct": "have / been",
        "level": "B1",
        "explain": (
            "Present Perfect для опыта в жизни ('never' = сигнал).\n"
            "Формула: have/has + V3. Be → was/were → been."
        ),
    },
    {
        "q": "If I ___ more time, I would learn Spanish.",
        "options": ["had", "have", "will have", "would have"],
        "correct": "had",
        "level": "B1",
        "explain": (
            "Условное предложение 2 типа — нереальная ситуация в настоящем.\n"
            "Формула: If + Past Simple, ___ would + V. После 'if' нет 'would'."
        ),
    },
    {
        "q": "The book ___ by millions of people.",
        "options": ["has been read", "has read", "is reading", "read"],
        "correct": "has been read",
        "level": "B1",
        "explain": (
            "Passive Voice в Present Perfect: have/has + been + V3.\n"
            "Книга — объект действия, а не тот, кто читает."
        ),
    },
    # === B2 ===
    {
        "q": "By next year, she ___ her degree.",
        "options": ["will have finished", "will finish", "finishes", "has finished"],
        "correct": "will have finished",
        "level": "B2",
        "explain": (
            "Future Perfect — действие будет завершено к моменту в будущем ('by next year').\n"
            "Формула: will have + V3."
        ),
    },
    {
        "q": "I wish I ___ harder for the exam.",
        "options": ["had studied", "studied", "would study", "have studied"],
        "correct": "had studied",
        "level": "B2",
        "explain": (
            "I wish + Past Perfect — сожаление о прошлом ('жаль, что я не сделал').\n"
            "Формула: had + V3."
        ),
    },
    {
        "q": "She said she ___ him the day before.",
        "options": ["had seen", "saw", "has seen", "would see"],
        "correct": "had seen",
        "level": "B2",
        "explain": (
            "Reported Speech (косвенная речь): Past Simple → Past Perfect.\n"
            "'I saw him yesterday' → She said she had seen him the day before."
        ),
    },
]


LEVEL_EVAL_PROMPT = (
    "You are an English level evaluator. A Russian-speaking learner took a quick test.\n\n"
    "Grammar quiz score: {score}/{total} correct.\n"
    "Breakdown by difficulty: {breakdown}\n\n"
    "Free writing sample:\n\"{free_text}\"\n\n"
    "Based on BOTH the quiz score and the writing sample, assign a CEFR level: "
    "A1, A2, B1, or B2.\n\n"
    "Reply in this EXACT format (the COMMENT must be in Russian):\n"
    "LEVEL: <A1/A2/B1/B2>\n"
    "COMMENT: <2-3 sentences in Russian about strengths and what to work on>"
)

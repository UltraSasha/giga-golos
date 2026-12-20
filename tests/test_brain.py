import pytest

from pisar import brain
from pisar.brain import (
    BrainError, COMMAND_PROMPT, CLEANUP_PROMPT_EN, CLEANUP_PROMPT_RU, SELECTION_PROMPT,
    action_label, build_prompt, cancelled_body, check_length, looks_like_refusal,
    parse_command, parse_redo, postprocess, strip_address, too_short_to_edit,
)


def test_parse_command():
    assert parse_command("Жду ответа. Голос, исправь") == ("Жду ответа.", "исправь")
    assert parse_command("Созвон в пять. Гига Голос, переведи на английский.") == ("Созвон в пять.", "переведи на английский")
    assert parse_command("просто текст") is None
    assert parse_command("Голос, сделай короче") is None   # нет текста
    assert parse_command("Привет, Голос") is None           # нет команды
    assert parse_command("Голос, ещё раз") is None
    # побеждает последнее обращение
    assert parse_command("Голос, сократи. Тут текст. Голос, переведи") == ("Голос, сократи. Тут текст.", "переведи")


def test_cancel():
    assert cancelled_body("Купить хлеб. Голос, отмена") == "Купить хлеб."
    assert cancelled_body("Голос, отбой!") == ""
    assert cancelled_body("Гига Голос, отмени.") == ""
    assert cancelled_body("Голос, отмена, и ещё текст") is None
    assert cancelled_body("обычный текст") is None


def test_strip_address():
    assert strip_address("Голос, сделай короче") == "сделай короче"
    assert strip_address("Гига Голос, переведи.") == "переведи"
    assert strip_address("сделай короче") == "сделай короче"


@pytest.mark.parametrize("command, label", [
    ("переведи на английский", "Перевожу…"), ("сделай короче", "Сокращаю…"),
    ("сократи", "Сокращаю…"), ("сделай мягче", "Сглаживаю…"), ("вежливо", "Сглаживаю…"),
    ("исправь ошибки", "Исправляю…"), ("как-нибудь", "Причёсываю…"), (None, "Причёсываю…"),
])
def test_action_label(command, label):
    assert action_label(command) == label


def test_too_short():
    assert too_short_to_edit("раз два три", True)
    assert not too_short_to_edit("раз два три", False)
    assert not too_short_to_edit(" ".join(["слово"] * 12), True)
    assert too_short_to_edit(" ".join(["слово"] * 11), True)


def test_refusal():
    assert looks_like_refusal("I'm sorry, I can't do that", "привет")
    assert looks_like_refusal("Извините, не могу", "привет")
    assert not looks_like_refusal("Я не могу уснуть", "я не могу уснуть")
    assert not looks_like_refusal("Привет", "привет")


def test_check_length():
    check_length("x" * 4000, "a")
    with pytest.raises(BrainError):
        check_length("x" * 4001, "a")
    check_length("x" * 8000, "a" * 2000)
    with pytest.raises(BrainError):
        check_length("x" * 8001, "a" * 2000)


def test_build_prompt():
    from pisar.brain import GENDER_NOTE
    note = "\n\nРОД АВТОРА. " + GENDER_NOTE["male"]
    assert build_prompt({}, None, False) == CLEANUP_PROMPT_RU + note
    assert build_prompt({"prompt_cleanup": "мой"}, None, False) == "мой" + note
    assert build_prompt({}, "короче", False) == COMMAND_PROMPT + note
    assert build_prompt({}, "короче", True) == SELECTION_PROMPT + note
    assert build_prompt({"prompt_command": "К", "prompt_selection": ""}, "короче", False) == "К" + note
    assert build_prompt({"prompt_selection": "В"}, "короче", True) == "В" + note
    female = build_prompt({"user_gender": "female"}, None, False)
    assert female.endswith(GENDER_NOTE["female"])
    # подсказки объясняют теги, в которых придёт текст
    assert "<диктовка>" in CLEANUP_PROMPT_RU and "<команда>" in COMMAND_PROMPT
    assert "<текст>" in SELECTION_PROMPT and "<dictation>" in CLEANUP_PROMPT_EN


def test_user_message():
    from pisar.brain import user_message
    assert user_message("привет", None, False) == "<диктовка>привет</диктовка>"
    assert user_message("привет", "короче", False) == "<команда>короче</команда>\n<диктовка>привет</диктовка>"
    assert user_message("привет", "короче", True) == "<команда>короче</команда>\n<текст>привет</текст>"


def test_unwrap_answer():
    from pisar.brain import unwrap_answer
    assert unwrap_answer("<диктовка>Привет.</диктовка>", "привет") == "Привет."
    assert unwrap_answer("Исправленный текст:\nПривет.", "привет") == "Привет."
    assert unwrap_answer("Текст: Привет.", "привет") == "Привет."
    assert unwrap_answer("«Привет, мир.»", "привет мир") == "Привет, мир."
    assert unwrap_answer('"Hello."', "привет") == "Hello."
    # кавычки внутри и кавычки в самой диктовке не трогаем
    assert unwrap_answer("«Да» и «нет»", "да и нет") == "«Да» и «нет»"
    assert unwrap_answer("«Цитата.»", "«цитата»") == "«Цитата.»"
    assert unwrap_answer("Текст: договор готов.", "текст: договор готов") == "Текст: договор готов."
    assert unwrap_answer("  Обычный ответ.  ", "обычный ответ") == "Обычный ответ."


@pytest.mark.parametrize("text, expected", [
    ("Голос, ещё раз", ""),
    ("Голос, еще раз", ""),
    ("Голос, ещё раз, сделай официальнее", "сделай официальнее"),
    ("Гига голос, переделай короче", "короче"),
    ("Голос, заново", ""),
    ("Голос, снова.", ""),
    ("Голос, переделать!", ""),
    ("Голос, заново, сделай короче.", "сделай короче"),
    ("Привет. Голос, ещё раз", None),
    ("Голос, сделай короче", None),
    ("Голос, переделайте", None),
    ("просто текст", None),
])
def test_parse_redo(text, expected):
    assert parse_redo(text) == expected


def test_postprocess():
    cfg = {"drop_hesitations": True, "dictionary": True}
    d = {"гитхаб": "GitHub"}
    assert postprocess("Э-э, залей на гитхаб — быстро", cfg, d) == "Залей на GitHub, быстро"
    assert postprocess("э-э гитхаб", {}, d) == "э-э гитхаб"
    assert postprocess("э-э гитхаб", {"drop_hesitations": True}, d) == "гитхаб"


def test_gender_note_in_every_prompt():
    for g, word in (("male", "мужчина"), ("female", "женщина")):
        cfg = {"user_gender": g}
        assert word in brain.build_prompt(cfg, None, False)
        assert word in brain.build_prompt(cfg, "сократи", False)
        assert word in brain.build_prompt(cfg, "сократи", True)
    assert "мужчина" in brain.build_prompt({}, None, False)


def test_context_hints():
    from pisar.brain import context_hints
    ctx = {"питон": "Python", "по моему": "по-моему"}
    h = context_hints("Скрипт на Питон написал", ctx)
    assert "«питон» → «Python»" in h and "по-моему" not in h
    assert context_hints("Питоны живут в тропиках", ctx) == ""
    assert "«по моему» → «по-моему»" in context_hints("ну по  моему так", ctx)
    assert context_hints("", ctx) == "" and context_hints("питон", {}) == ""


# ── обращение «Голос»: только после паузы и с просьбой после
import pytest  # noqa: E402

from pisar import brain as _b  # noqa: E402


@pytest.mark.parametrize("text,expected", [
    ("Встреча в среду. Голос, переведи на английский", ("Встреча в среду.", "переведи на английский")),
    ("Встреча в пятницу, голос, переведи на английский", ("Встреча в пятницу", "переведи на английский")),
    ("Мы решили выпустить релиз в среду. Голос сделай официальнее.", ("Мы решили выпустить релиз в среду.", "сделай официальнее")),
    ("Текст письма. Гига Голос, сократи", ("Текст письма.", "сократи")),
    ("Текст письма гига голос сократи", ("Текст письма", "сократи")),
    ("Привет. Голос: исправьте ошибки", ("Привет.", "исправьте ошибки")),
])
def test_golos_command(text, expected):
    assert _b.parse_command(text) == expected


@pytest.mark.parametrize("text", [
    "Это мой голос, послушай",                  # перед «голос» слово, а не пауза
    "У неё красивый голос. Голос у неё хороший",  # после «Голос» не просьба
    "Голос, мой хороший, вернулся",              # «мой» — не просьба
    "Я слышал голос переведи это",               # нет паузы перед «голос»
    "Его голос сорвался",
    "Тембр, голос, манера держаться",            # перечисление: «манера» — не просьба
])
def test_golos_not_a_command(text):
    assert _b.parse_command(text) is None


def test_golos_cancel_and_redo():
    assert _b.cancelled_body("Ой, не то. Голос, отмена") == "Ой, не то."
    assert _b.cancelled_body("Перепиши, голос, отмена.") == "Перепиши"
    assert _b.cancelled_body("Гига Голос отмена") == ""
    assert _b.cancelled_body("Это был его голос отмена всего") is None
    assert _b.cancelled_body("отличный голос отмена") is None     # перед «голос» слово
    assert _b.parse_redo("Голос, ещё раз, попроще") == "попроще"
    assert _b.parse_redo("Голос, переделай") == ""
    assert _b.parse_redo("Мой голос ещё раз") is None
    assert _b.strip_address("Голос, сделай короче.") == "сделай короче"
    assert _b.strip_address("Голосовое сообщение перепиши") == "Голосовое сообщение перепиши"


def test_pisar_is_just_a_word_now():
    """После переименования «Писарь» — обычное слово, а не обращение."""
    assert _b.parse_command("Текст. Писарь, переведи") is None
    assert _b.cancelled_body("Это старое имя, Писарь. Отмена") is None
    assert _b.cancelled_body("Писарь, отмена") is None
    assert _b.parse_redo("Писарь, ещё раз") is None
    assert _b.strip_address("Писарь, сделай короче") == "Писарь, сделай короче"
    assert _b.cancelled_body("Бла-бла, пизмена.") is None


@pytest.mark.parametrize("text", [
    "Она запела. Голос мамы дрожал от волнения.",
    "Слышно плохо. Голос Пети пропадает",
    "Он вошёл. Голос певицы звенел",
    "Всё стихло, голос солиста сорвался",
    "Тишина. Голос случай описал",
])
def test_golos_noun_phrases_are_not_commands(text):
    assert _b.parse_command(text) is None


@pytest.mark.parametrize("text,command", [
    ("Текст письма. Голос, пожалуйста, переведи на английский", "пожалуйста, переведи на английский"),
    ("Текст письма. Голос, а теперь сделай короче", "а теперь сделай короче"),
    ("Текст письма. Голос, можешь перевести на английский", "можешь перевести на английский"),
    ("Текст письма. Голос, сформулируй вежливее", "сформулируй вежливее"),
    ("Текст письма. Голос, переведите", "переведите"),
])
def test_golos_polite_commands(text, command):
    assert _b.parse_command(text) == ("Текст письма.", command)


def test_golos_snova_is_text_unless_request():
    assert _b.parse_redo("Голос снова дрожал, когда он говорил") is None
    assert _b.parse_redo("Голос заново зазвучал") is None
    assert _b.parse_redo("Голос, снова") == ""
    assert _b.parse_redo("Голос, заново, сделай короче") == "сделай короче"
    assert _b.parse_redo("Голос, ещё раз, попроще") == "попроще"


# ── обращения из настроек (wake_words)
@pytest.fixture
def wake():
    """Поменять обращения на время теста и вернуть встроенные после."""
    yield _b.set_wake_words
    _b.set_wake_words(_b.DEFAULT_WAKE_WORDS)


def test_custom_single_word_needs_pause_and_request(wake):
    wake(["секретарь"])
    assert _b.parse_command("Встреча в среду. Секретарь, переведи на английский") == \
        ("Встреча в среду.", "переведи на английский")
    assert _b.parse_command("Текст письма. СЕКРЕТАРЬ, пожалуйста, сократи") == \
        ("Текст письма.", "пожалуйста, сократи")
    assert _b.parse_command("Позвонил наш секретарь переведи звонок") is None   # без паузы
    assert _b.parse_command("Отчёт готов. Секретарь ушёл домой") is None        # не просьба
    # прежнее обращение больше не работает
    assert _b.parse_command("Встреча в среду. Голос, переведи") is None
    assert _b.wake_words() == ["секретарь"]


def test_custom_multi_word_always(wake):
    wake(["Эй   Помощник", "умный ёжик"])
    assert _b.parse_command("Текст письма эй помощник сократи") == ("Текст письма", "сократи")
    assert _b.parse_command("Текст письма, эй, помощник: что-нибудь придумай") == \
        ("Текст письма", "что-нибудь придумай")
    assert _b.parse_command("Текст. Умный ежик, переведи") == ("Текст.", "переведи")
    assert _b.parse_command("Текст письма помощник сократи") is None


def test_custom_cancel_redo_strip(wake):
    wake(["секретарь", "эй помощник"])
    assert _b.cancelled_body("Купить хлеб. Секретарь, отмена") == "Купить хлеб."
    assert _b.cancelled_body("наш секретарь отмена") is None          # перед словом не пауза
    assert _b.cancelled_body("Купить хлеб эй помощник отбой") == "Купить хлеб"
    assert _b.cancelled_body("Секретарь, отмена, и ещё текст") is None
    assert _b.parse_redo("Секретарь, ещё раз, попроще") == "попроще"
    assert _b.parse_redo("Эй помощник, переделай") == ""
    assert _b.parse_redo("Секретарь снова опоздал") is None
    assert _b.parse_redo("Привет. Секретарь, ещё раз") is None
    assert _b.strip_address("Секретарь, сделай короче.") == "сделай короче"
    assert _b.strip_address("Эй помощник сделай короче") == "сделай короче"
    assert _b.strip_address("Голос, сделай короче") == "Голос, сделай короче"


def test_wake_words_escaped_and_normalized(wake):
    assert wake(["", "  ", "ой", "а+б", "а+бв", "Ёлка", "ёлка", "c++ бот"]) == ["а+бв", "елка", "c++ бот"]
    assert _b.parse_command("Текст. Ёлка, переведи") == ("Текст.", "переведи")
    assert _b.parse_command("Текст. А+бв, переведи") == ("Текст.", "переведи")
    assert _b.parse_command("Текст. Аабв, переведи") is None
    assert _b.parse_command("Текст c++ бот сократи") == ("Текст", "сократи")
    assert wake("секретарь, эй помощник") == ["секретарь", "эй помощник"]   # строка — через запятую


def test_no_wake_words_no_commands(wake):
    assert wake([]) == []
    assert _b.parse_command("Текст. Голос, переведи") is None
    assert _b.parse_command("Текст гига голос сократи") is None
    assert _b.cancelled_body("Текст. Голос, отмена") is None
    assert _b.parse_redo("Голос, ещё раз") is None
    assert _b.strip_address("Голос, сделай короче.") == "Голос, сделай короче"


def test_default_wake_words_restore_behaviour(wake):
    wake(["секретарь"])
    assert wake(_b.DEFAULT_WAKE_WORDS) == ["голос", "гига голос"]
    assert _b.parse_command("Жду ответа. Голос, исправь") == ("Жду ответа.", "исправь")
    assert _b.parse_command("Это мой голос, послушай") is None
    assert _b.cancelled_body("Гига Голос отмена") == ""
    assert _b.parse_redo("Гига голос, переделай короче") == "короче"
    assert _b.strip_address("Гига Голос, переведи.") == "переведи"

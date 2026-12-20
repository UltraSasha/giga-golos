"""Обработка текста на компьютере, без сети и без нейросети: паразиты, тире,
простая пунктуация, метка в конце, пробел между диктовками, словарь замен.

Только стандартная библиотека. Правила повторяют приложение для Windows слово в слово.
"""
from __future__ import annotations

import re

# ───────────────────────────── запинки («э-э», «м-м») ─────────────────────────────
# Одинокое «а» — союз, а «мм» — миллиметры, их не трогаем. Звук в кавычках — это
# разговор о самом звуке. Python не знает \p{L}, поэтому «буква или цифра» — это [^\W_].
_SOUND = re.compile(
    r"(?<![^\W_])(?<![«\"„“-])"
    r"(?:[эЭ]+(?:-[эЭ]+)*[мМ]*|[аА]+(?:-[аА]+)+|[аА]{3,}|[мМ]+(?:-[мМ]+)+|[мМ]{3,})"
    r"(?![^\W_])(?![»\"“”-])"
)
_SPACES = re.compile(r"[ \t]{2,}")
_SENTENCE_ENDS = ".!?…"
_AFTER_SOUND = ",.!?…"


def drop_hesitations(text: str) -> str:
    """Вырезает «э-э», «а-а», «м-м». «Ну», «вот», «короче» не трогает: это дело нейросети."""
    if not _SOUND.search(text):
        return text
    result: list[str] = []   # собираем кусками, длину считаем по склейке
    at = 0
    capitalize = False

    def current() -> str:
        return "".join(result)

    def push(chunk: str) -> None:
        nonlocal capitalize
        if not chunk:
            return
        result.append(chunk[0].upper() + chunk[1:] if capitalize else chunk)
        capitalize = False

    for match in _SOUND.finditer(text):
        if match.start() < at:
            continue
        push(text[at:match.start()])
        at = match.end()
        built = current().rstrip(" \t")
        opens_sentence = not built or built[-1] in _SENTENCE_ENDS or built[-1] == "\n"
        if opens_sentence:
            # «А-а, просто сразу» -> «Просто сразу»: звук уходит вместе со своей пунктуацией
            while at < len(text) and text[at] in _AFTER_SOUND:
                at += 1
            while at < len(text) and text[at] in " \t":
                at += 1
            if match.group()[0].isupper():
                capitalize = True
            continue
        result = [built]
        nxt = text[at] if at < len(text) else None
        if built.endswith(","):
            if nxt == ",":
                # «сообщения, э-э, которые» -> «сообщения, которые»: одной запятой хватит
                at += 1
            elif nxt is None or nxt in _SENTENCE_ENDS:
                # «завтра, э-э.» -> «завтра.»
                result = [built[:-1]]
    push(text[at:])

    cleaned = _SPACES.sub(" ", current()).strip().rstrip(",").rstrip()
    return cleaned if any(c.isalnum() for c in cleaned) else ""


# ───────────────────────────── длинные тире ─────────────────────────────
# То же правило, что в giga_core.without_dashes. Копия, а не импорт: giga_core
# тянет numpy и onnxruntime, а здесь хватает одной стандартной библиотеки.
_DASH = "[—–]"
_DASH_RULES = [(re.compile(p), w) for p, w in (
    (rf"(?<=\d){_DASH}(?=\d)", "-"),
    (rf"^\s*{_DASH}\s*", ""),
    (rf"\s*{_DASH}\s*$", ""),
    (rf"(?<=[,.!?…:;])\s*{_DASH}\s*", " "),
    (rf"\s*{_DASH}\s*", ", "),
)]


def drop_dashes(text: str) -> str:
    """Тире между словами станет запятой, рядом с другим знаком или с краю — пропадёт, «5—10» станет «5-10»."""
    if "—" not in text and "–" not in text:
        return text
    for rule, replacement in _DASH_RULES:
        text = rule.sub(replacement, text)
    return text


# ───────────────────────────── простая пунктуация ─────────────────────────────
_ENDS = frozenset(".!?…;")


def simple_syntax(text: str) -> str:
    """Одна фраза, как в чате: с маленькой буквы и без точки в конце. Несколько фраз не трогаем."""
    t = text.strip()
    if not t or "\n" in t:
        return text
    # конец фразы посреди текста — значит фраз несколько («т.д.» тоже сюда: не гадаем за человека)
    if any(c in _ENDS for c in t[:-1]):
        return text
    result = t
    # вопрос и восклицание несут смысл, уходит только точка
    if result.endswith("."):
        result = result[:-1]
    # аббревиатуры не трогаем: опускаем только заглавную, с которой началась фраза
    first_word = result.split(" ")[0]
    all_caps = len(first_word) > 1 and first_word == first_word.upper()
    if not all_caps and result and result[0].isupper():
        result = result[0].lower() + result[1:]
    return result


# ───────────────────────────── метка в конце ─────────────────────────────
END_MARK_MAX = 3   # длиннее — это уже подпись, а не разделитель


def clean_end_mark(mark: str | None) -> str:
    """Метка как хранится: без пробелов по краям, не длиннее трёх знаков."""
    m = (mark or "").strip()
    return m[:END_MARK_MAX]


def apply_end_mark(text: str, mark: str | None) -> str:
    """Ставит метку в конец. Точка в конце уступает ей место, «?», «!» и «…» остаются."""
    m = clean_end_mark(mark)
    t = text.rstrip()
    if not m or not t:
        return text
    if t.endswith(m):
        return t
    if t[-1] == "." and not t.endswith(".."):
        t = t[:-1].rstrip()
    return t + m


# ───────────────────────────── пробел между диктовками ─────────────────────────────
_CLOSING = ".,!?;:…)]}»\"”'’%"
_OPENING = "«\"“(["


def needs_separator(char_before: str | None, text: str) -> bool:
    """Нужен ли пробел перед вставкой: после слова или закрывающего знака, если текст начинается со слова.
    В начале поля или строки, после пробела и открывающей скобки — не нужен."""
    if not char_before or not text:
        return False
    b = char_before[-1]
    first = text[0]
    after_word = b.isalnum() or b in _CLOSING
    starts_word = first.isalnum() or first in _OPENING
    return after_word and starts_word


# ───────────────────────────── словарь замен ─────────────────────────────
_SENTENCE_START_SKIP = " \t«\"“([„"


def _starts_sentence(text: str, pos: int) -> bool:
    before = text[:pos].rstrip(_SENTENCE_START_SKIP)
    return not before or before[-1] in ".!?…\n"


def _norm_key(key: str) -> str:
    return " ".join(key.split()).casefold()


def apply_dictionary(text: str, pairs: dict[str, str]) -> str:
    """Замены из словаря пользователя: целые слова и фразы, без учёта регистра, длинные ключи вперёд.
    Значение вставляется как есть; если заменённое слово открывало фразу с заглавной, а значение
    начинается с маленькой, первая буква значения станет заглавной."""
    table = {_norm_key(k): v for k, v in (pairs or {}).items() if k and k.strip()}
    if not table or not text:
        return text
    keys = sorted(table, key=len, reverse=True)
    # пробелы между словами ключа — любые; границы слова юникодные, работают и для кириллицы
    alternatives = [r"\s+".join(re.escape(w) for w in k.split(" ")) for k in keys]
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)", re.IGNORECASE)

    def replace(m: re.Match) -> str:
        value = table[_norm_key(m.group())]
        if value and value[0].islower() and m.group()[0].isupper() and _starts_sentence(m.string, m.start()):
            return value[0].upper() + value[1:]
        return value

    return pattern.sub(replace, text)


# ───────────────────────────── надиктованная пунктуация ─────────────────────────────
# Команда — это слово в именительном падеже. «Поставь запятую», «без запятой» — разговор
# о знаках, их не трогаем. Ложная замена хуже пропущенной, поэтому сомнение = не команда.
_COMMANDS: dict[str, tuple[str, str]] = {
    "запятая": ("mark", ","), "точка": ("mark", "."), "точка с запятой": ("mark", ";"),
    "двоеточие": ("mark", ":"), "вопросительный знак": ("mark", "?"),
    "восклицательный знак": ("mark", "!"), "многоточие": ("mark", "…"),
    "три точки": ("mark", "…"), "тире": ("dash", "—"), "дефис": ("hyphen", "-"),
    "новая строка": ("nl", "\n"), "с новой строки": ("nl", "\n"), "перенос строки": ("nl", "\n"),
    "новый абзац": ("nl", "\n\n"), "с нового абзаца": ("nl", "\n\n"), "абзац": ("para", "\n\n"),
    "открыть скобку": ("open", "("), "открой скобку": ("open", "("),
    "закрыть скобку": ("close", ")"), "закрой скобку": ("close", ")"),
    "открыть кавычки": ("open", "«"), "открой кавычки": ("open", "«"),
    "закрыть кавычки": ("close", "»"), "закрой кавычки": ("close", "»"),
}


def _norm_word(w: str) -> str:
    return w.lower().replace("ё", "е")


def _phrase_pattern(phrase: str) -> str:
    # е и ё взаимозаменяемы: нейросеть пишет и так и так
    return r"\s+".join(w.replace("е", "[её]") for w in phrase.split(" "))


_ALTS = "|".join(_phrase_pattern(p) for p in sorted(_COMMANDS, key=len, reverse=True))
# Нейросеть иногда сама берёт команду в кавычки: «точка» -> "точка". Если в кавычках только
# команда (и знаки внутри), то кавычки уходят вместе со словом. Эта ветка стоит первой.
_CMD_RE = re.compile(
    r"(?P<q>[«\"“„]\s*(?P<qcmd>" + _ALTS + r")[\s,.;:!?…]*[»\"”“])"
    r"|(?<![^\W_])(?:" + _ALTS + r")(?![^\W_])", re.IGNORECASE)

# слова перед командой, после которых это речь о знаке, а не команда
_BLOCK_BEFORE = frozenset(_norm_word(w) for w in (
    "в во на до от из с со у к по через за под над о об про без для при между "
    "эта это та такая какая одна первая вторая последняя нулевая ключевая главная "
    "контрольная высшая отправная ваша наша моя твоя его её их слово знак").split())
# устойчивые «точка зрения», «точка ру»
_TOCHKA_NEXT = frozenset(_norm_word(w) for w in (
    "зрения доступа отсчёта кипения замерзания опоры роста сбора невозврата входа выхода "
    "продаж ru ру ком com net").split())

# перед командой в кавычках эти слова тоже значат «говорим о слове»
_BLOCK_BEFORE_QUOTED = _BLOCK_BEFORE | frozenset(("буква", "термин", "называется", "написано", "надпись"))

_MARKS = ",.;:!?…"
_SENT = ".!?…"
_WORD_BEFORE = re.compile(r"([^\W_]+)[\W_]*$")
_WORD_AFTER = re.compile(r"[\W_]*([^\W_]+)")


def _in_quotes(before: str) -> bool:
    # «запятая» в кавычках — разговор о самом слове
    return (before.count("«") > before.count("»") or before.count("“") > before.count("”")
            or before.count('"') % 2 == 1)


def _is_command(text: str, m: re.Match, kind: str, seg_start: int, phrase: str) -> bool:
    start, end = m.start(), m.end()
    before = text[:start]
    if _in_quotes(before):
        return False
    # seg_start — конец предыдущей настоящей команды: слово перед ней («знак» в «знак тире») не мешает
    prev = _WORD_BEFORE.search(text[seg_start:start]) if seg_start else _WORD_BEFORE.search(before)
    prev_word = _norm_word(prev.group(1)) if prev else ""
    if prev_word in (_BLOCK_BEFORE_QUOTED if m.group("q") else _BLOCK_BEFORE):
        return False
    if phrase == "точка":
        nxt = re.match(r"\s+([^\W_]+)", text[end:])
        if nxt and _norm_word(nxt.group(1)) in _TOCHKA_NEXT:
            return False
        # «и точка» — это нажим («решено, и точка»); «решено и. Дальше» всё равно вышло бы хуже
        if prev_word == "и":
            return False
    if kind == "para":
        # одинокий «абзац» — команда, только если это отдельная фраза
        b = before.rstrip(" \t")
        a = text[end:].lstrip(" \t")
        return (not b or b[-1] in _SENT + "\n") and (not a or a[0] in _SENT + "\n")
    return True


def _first_letter(s: str) -> int:
    for i, c in enumerate(s):
        if c.isalpha():
            return i
        if c not in "«\"“(„":
            break
    return -1


def spoken_punctuation(text: str) -> str:
    """«Привет запятая как дела» -> «Привет, как дела». Команда срабатывает только по контексту;
    пунктуацию, которую нейросеть поставила рядом с ней, убираем: знак команды главнее."""
    if not _CMD_RE.search(text):
        return text      # быстрый путь: без команд текст не меняется ни на байт
    found: list[tuple[re.Match, str, str]] = []
    seg_start = 0
    for m in _CMD_RE.finditer(text):
        phrase = " ".join((m.group("qcmd") or m.group()).split()).lower().replace("ё", "е")
        kind, value = _COMMANDS[phrase]
        if _is_command(text, m, kind, seg_start, phrase):
            found.append((m, "nl" if kind == "para" else kind, value))
            seg_start = m.end()
    if not found:
        return text

    out = ""
    pos = 0
    strip_after: str | None = None   # что съесть в начале следующего куска (None — это начало текста)
    need_space = False
    case = None                      # "up" / "down": как поправить первую букву следующего куска
    lower_ok = False                 # маленькую букву ставим, только если нейросеть сама начала фразу
    for m, kind, value in found + [(None, "", "")]:
        chunk = text[pos:m.start() if m else len(text)]
        if strip_after is not None:
            rest = chunk.lstrip(strip_after)
            lower_ok = lower_ok or any(c in _SENT for c in chunk[:len(chunk) - len(rest)])
            chunk = rest
        if chunk:
            i = _first_letter(chunk)
            if i >= 0 and case == "up":
                chunk = chunk[:i] + chunk[i].upper() + chunk[i + 1:]
            elif i >= 0 and case == "down" and lower_ok:
                word = re.match(r"[^\W_]+", chunk[i:]).group()
                # аббревиатуры и «Я» остаются как были
                if not (len(word) > 1 and word.isupper()) and word != "Я":
                    chunk = chunk[:i] + chunk[i].lower() + chunk[i + 1:]
            if need_space and not chunk[0].isspace() and chunk[0] not in _MARKS + ")»":
                chunk = " " + chunk
            out += chunk
            case, lower_ok, need_space = None, False, False
        if m is None:
            break
        pos = m.end()
        if kind == "mark":
            out = out.rstrip(" \t" + _MARKS) + value
            need_space, strip_after = True, " \t" + _MARKS
            case = "up" if value in _SENT else "down"
        elif kind == "dash":
            out = out.rstrip(" \t,.;:")
            out += (" " if out and out[-1] not in "\n(«" else "") + value
            need_space, strip_after, case = True, " \t" + _MARKS, "down"
        elif kind == "hyphen":
            out = out.rstrip(" \t,.;:") + value
            need_space, strip_after, case = False, " \t" + _MARKS, "down"
        elif kind == "nl":
            # точку, которую нейросеть поставила перед переносом, оставляем: она закрывает фразу
            out = out.rstrip(" \t,;:") + value
            need_space, strip_after, case = False, " \t" + _MARKS, "up"
        elif kind == "open":
            out = out.rstrip(" \t")
            opens_sentence = not out or out[-1] in _SENT + "\n"
            out += (" " if out and out[-1] not in "\n(«" else "") + value
            need_space, strip_after = False, " \t" + _MARKS
            case = "up" if opens_sentence else None
        else:   # close
            out = out.rstrip(" \t,.;:") + value
            need_space, strip_after, case = True, " \t", None
    return out

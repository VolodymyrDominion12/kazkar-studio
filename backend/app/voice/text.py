"""Нормалізатор українського тексту для TTS (FR-003-01)."""

import re
from dataclasses import dataclass, field

from num2words import num2words

APOSTROPHE = "ʼ"  # ʼ — модифікаторний апостроф, рекомендований для української
_WRONG_APOSTROPHES = "'’‘`´ʹ′"
_LETTER = r"[A-Za-zА-Яа-яІіЇїЄєҐґ]"
_APOS_RE = re.compile(rf"(?<={_LETTER})[{re.escape(_WRONG_APOSTROPHES)}](?={_LETTER})")

# Аудіотеги ElevenLabs, які ми свідомо підтримуємо
KNOWN_TAGS = {
    "whispers", "giggles", "laughs", "sighs", "excited", "sad", "angry", "happy", "curious",
    "surprised", "crying", "shouting", "softly", "sarcastic", "mischievously", "pause",
}
_TAG_RE = re.compile(r"\[([^\[\]]{1,40})\]")
_NUM_RE = re.compile(r"(?<![\w.,])(\d+)(?:[.,](\d+))?(?![\w])")


@dataclass
class Normalized:
    text: str
    warnings: list[str] = field(default_factory=list)


def _number(m: re.Match) -> str:
    whole, frac = m.group(1), m.group(2)
    if frac:
        return f"{num2words(int(whole), lang='uk')} кома {num2words(int(frac), lang='uk')}"
    return num2words(int(whole), lang="uk")


def _plain(chunk: str) -> str:
    chunk = _NUM_RE.sub(_number, chunk)
    return _APOS_RE.sub(APOSTROPHE, chunk)


def normalize(text: str, emotion: str = "", keep_tags: bool = True) -> Normalized:
    """Числа прописом, правильні апострофи, аудіотеги.

    keep_tags=False — для моделей без аудіотегів: теги вирізаються, щоб їх не прочитали вголос.
    """
    warnings: list[str] = []
    if emotion.strip():
        text = f"[{emotion.strip()}] {text}"

    out, pos = [], 0
    for m in _TAG_RE.finditer(text):
        out.append(_plain(text[pos:m.start()]))
        tag = m.group(1).strip().lower()
        if tag not in KNOWN_TAGS:
            warnings.append(f"Невідомий аудіотег [{tag}] — модель може прочитати його вголос")
        if keep_tags:
            out.append(f"[{tag}]")
        pos = m.end()
    out.append(_plain(text[pos:]))

    result = re.sub(r"\s+", " ", "".join(out)).strip()
    # num2words дає числівник у називному відмінку чоловічого роду («два», «один»)
    if _NUM_RE.search(_TAG_RE.sub("", text)):
        warnings.append("Числа замінено словами — перевірте рід і відмінок (напр., «дві хвилинки»)")
    if not _TAG_RE.sub("", result).strip():
        warnings.append("Репліка порожня")
    return Normalized(result, warnings)


def speech_chars(text: str) -> int:
    """Кількість символів без тегів — основа оцінки тривалості й вартості."""
    return len(_TAG_RE.sub("", text).strip())


def display_text(text: str) -> str:
    """Текст для субтитрів: як у сценарії, але без аудіотегів."""
    return re.sub(r"\s+", " ", _TAG_RE.sub("", text)).strip()

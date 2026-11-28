"""Spec 009: метадані відео — чиста логіка без БД.

⚠️ Ліміти полів і правила розділів — з довідки YouTube (не з документації API): назва ≤ 100
символів, опис ≤ 5000 байт, теги разом ≤ 500 символів, без «<» і «>»; розділи — перший 0:00,
щонайменше 3, кожен ≥ 10 с.
"""

from dataclasses import dataclass

TITLE_MAX = 100
DESCRIPTION_MAX_BYTES = 5000
TAGS_MAX_CHARS = 500
MIN_CHAPTERS, MIN_CHAPTER_S = 3, 10.0
STYLIZED = {"storybook_2d", "claymation", "cutout", "anime"}


def _clean(text: str) -> str:
    return (text or "").replace("<", "‹").replace(">", "›")


def fit_title(title: str) -> str:
    t = " ".join(_clean(title).split())
    return t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 1].rstrip() + "…"


def fit_description(text: str) -> str:
    data = _clean(text).strip().encode()
    if len(data) <= DESCRIPTION_MAX_BYTES:
        return data.decode()
    return data[:DESCRIPTION_MAX_BYTES - 3].decode(errors="ignore").rstrip() + "…"


def tag_cost(tag: str) -> int:
    """YouTube рахує кому між тегами і лапки навколо тегу з пробілом."""
    return len(tag) + (2 if " " in tag else 0) + 1


def fit_tags(tags: list[str]) -> list[str]:
    out, seen, used = [], set(), 0
    for raw in tags:
        t = " ".join(_clean(raw).replace(",", " ").lstrip("#").split())
        if not t or t.lower() in seen:
            continue
        if used + tag_cost(t) > TAGS_MAX_CHARS + 1:
            break
        out.append(t)
        seen.add(t.lower())
        used += tag_cost(t)
    return out


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    h, m, sec = s // 3600, s // 60 % 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


@dataclass
class Chapter:
    start: float
    title: str


def chapters(scenes: list[Chapter], duration: float) -> list[Chapter]:
    """US-009-02: таймкоди зі стартів сцен. Короткі сцени зливаються з попередньою;
    якщо розділів < 3 — таймкодів немає (YouTube їх не покаже)."""
    items = sorted(scenes, key=lambda c: c.start)
    if not items:
        return []
    items[0] = Chapter(0.0, items[0].title)  # перший розділ завжди з 0:00 (разом з інтро)
    merged: list[Chapter] = []
    for c in items:  # сцена, що почалась < 10 с після попереднього розділу, зливається з ним
        if not merged or c.start - merged[-1].start >= MIN_CHAPTER_S:
            merged.append(c)
    if merged and duration - merged[-1].start < MIN_CHAPTER_S:
        merged.pop()
    return merged if len(merged) >= MIN_CHAPTERS else []


def chapters_text(items: list[Chapter]) -> str:
    return "\n".join(f"{fmt_ts(c.start)} {c.title}" for c in items)


def compose_description(base: str, chs: list[Chapter], related_url: str = "",
                        footer: str = "") -> str:
    parts = [base.strip()]
    if related_url:
        parts.append(f"▶ Повна серія: {related_url}")
    if chs:
        parts.append("Таймкоди:\n" + chapters_text(chs))
    if footer.strip():
        parts.append(footer.strip())
    return fit_description("\n\n".join(p for p in parts if p))


def synthetic_hint(style_preset: str) -> tuple[bool, str]:
    """FR-009-03: підказка за критерієм реалістичності; рішення — за автором.

    ⚠️ Правила YouTube (з довідки): позначати треба реалістичний змінений/синтетичний вміст,
    який глядач може сприйняти за справжній; явно казкова анімація зазвичай не потребує позначки.
    """
    if style_preset in STYLIZED:
        return False, ("Стиль серіалу явно мальований/казковий — глядач не сприйме його за "
                       "реальну зйомку, тож позначка зазвичай не потрібна. Але якщо є "
                       "реалістичні люди, місця чи події — позначте.")
    return True, ("Стиль може виглядати реалістично — YouTube вимагає позначати реалістичний "
                  "синтетичний вміст. Рекомендуємо позначити.")


def youtube_url(video_id: str, short: bool = False) -> str:
    return f"https://youtube.com/shorts/{video_id}" if short else f"https://youtu.be/{video_id}"

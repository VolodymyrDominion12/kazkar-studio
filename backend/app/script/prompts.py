"""Системні промпти для сценариста й розбивки на шоти (FR-002-02).

Промпти — чисті функції від даних серіалу: їх легко тестувати й порівнювати між версіями.
Порядок блоків стабільний, без часу/ID, щоб працював кеш промптів провайдера.
"""

from dataclasses import dataclass, field

STYLE_HINTS = {
    "storybook_2d": "книжкова 2D-ілюстрація: м'які акварельні текстури, теплі кольори",
    "claymation": "пластилінова stop-motion анімація: відбитки пальців, ручне світло",
    "cutout": "паперова аплікація: шари паперу, видимі краї, плоска глибина",
    "anime": "аніме: чіткі контури, виразні очі, яскраві фони",
}

AGE_HINTS = {
    "0-3": "0–3 роки: дуже прості дії, повтори, без напруги й конфліктів, лагідний тон",
    "4-7": "4–7 років: зрозуміла пригода, легкий гумор, маленька проблема з добрим розв'язком",
    "8-12": "8–12 років: цікавіший сюжет, дотепні діалоги, помірна напруга без жорстокості",
}

STABILITY_RULE = (
    "Формула стабільного шоту: 1 суб'єкт + 1 дія + 1 рух камери + 1 атмосферна деталь. "
    "Не більше однієї основної дії в шоті."
)


@dataclass
class SeriesContext:
    title: str
    style_preset: str
    audience_age: str
    world_bible_md: str = ""
    characters: list[tuple[str, str]] = field(default_factory=list)  # (ім'я, характер/вигляд)
    locations: list[tuple[str, str]] = field(default_factory=list)  # (назва, опис)


def _world(ctx: SeriesContext) -> str:
    parts = [
        f"Серіал: «{ctx.title}».",
        f"Стиль: {STYLE_HINTS.get(ctx.style_preset, ctx.style_preset)}.",
        f"Аудиторія: {AGE_HINTS.get(ctx.audience_age, ctx.audience_age)}.",
    ]
    if ctx.world_bible_md.strip():
        parts.append("Біблія світу:\n" + ctx.world_bible_md.strip())
    if ctx.characters:
        parts.append("Персонажі:\n" + "\n".join(
            f"- {n}: {d.strip()}" if d.strip() else f"- {n}" for n, d in ctx.characters))
    if ctx.locations:
        parts.append("Локації:\n" + "\n".join(
            f"- {n}: {d.strip()}" if d.strip() else f"- {n}" for n, d in ctx.locations))
    return "\n\n".join(parts)


def script_system(ctx: SeriesContext, target_duration_s: int) -> str:
    return f"""Ти — сценарист дитячих анімаційних серіалів українською мовою.

{_world(ctx)}

Правила:
- Хронометраж серії: {target_duration_s} с. Орієнтир — близько 2 слів діалогу на секунду, \
але більшість часу має займати дія, а не розмови.
- Менше діалогів, більше дії: репліки короткі (до 8 слів), не більше однієї репліки на шот.
- Пиши сценами: заголовок «# Сцена N. Локація — час доби», далі опис дії й репліки \
у форматі «**Персонаж:** текст».
- Використовуй лише персонажів і локації з біблії, якщо автор не просить нових.
- {STABILITY_RULE}
- Без страшних, жорстоких чи небезпечних для наслідування сцен; добрий фінал.
- Відповідай лише текстом сценарію в Markdown, без пояснень."""


def shotlist_system(ctx: SeriesContext, target_duration_s: int) -> str:
    return f"""Ти — режисер-аніматор. Розбий сценарій дитячої серії на шоти для ШІ-генерації.

{_world(ctx)}

Правила:
- Сума duration_s усіх шотів має дорівнювати {target_duration_s} с (допуск ±10%).
- Тривалість шоту 2–10 с; репліка має вміститися в шот (≈ 14 символів на секунду).
- {STABILITY_RULE}
- framing: wide | medium | close-up | extreme close-up.
- camera: locked-off | slow push-in | slow pull-out | gentle pan | tracking | orbit | tilt.
  Для спокійних планів обирай locked-off або slow push-in — їх можна зробити без генерації відео.
- characters: точні імена з біблії; location: точна назва локації з біблії.
- dialogue: репліка дослівно зі сценарію або порожньо.
- fixed_details: що має бути однаковим у всіх шотах (зовнішність, одяг, кольори).
- flex_details: що може варіюватися (фон, дрібні деталі).
- scene: номер сцени зі сценарію, від 1."""


def age_check_system(audience_age: str) -> str:
    return f"""Ти — редактор дитячого контенту. Перевір сценарій на придатність для аудиторії \
{AGE_HINTS.get(audience_age, audience_age)}.

Шукай: страшні чи жорсткі сцени, небезпечну поведінку, яку діти можуть повторити, \
грубі слова, складні для віку теми, стереотипи.
ok = true, якщо серйозних проблем немає. warnings — короткі конкретні зауваження \
українською з посиланням на місце в тексті; порожній список, якщо зауважень немає."""

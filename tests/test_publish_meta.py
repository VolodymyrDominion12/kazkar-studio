"""T3: метадані публікації — ліміти полів, таймкоди, підказка синтетики (FR-009-03)."""

from app.publishing import meta as m


def test_limits():
    assert len(m.fit_title("Ї" * 150)) == 100 and m.fit_title("a <b>") == "a ‹b›"
    desc = m.fit_description("я" * 4000)  # 8000 байт
    assert len(desc.encode()) <= 5000 and desc.endswith("…")
    tags = m.fit_tags(["#казка", "Казка", "для дітей", "a,b"] + [f"тег{i}" for i in range(200)])
    assert tags[:3] == ["казка", "для дітей", "a b"]
    assert sum(m.tag_cost(t) for t in tags) <= 501


def test_chapters_rules():
    scenes = [m.Chapter(2.0, "Ранок"), m.Chapter(30.0, "Ліс"), m.Chapter(35.0, "Галявина"),
              m.Chapter(70.0, "Вечір")]
    out = m.chapters(scenes, 100.0)
    assert [(c.start, c.title) for c in out] == [(0.0, "Ранок"), (30.0, "Ліс"), (70.0, "Вечір")]
    assert m.chapters_text(out).splitlines() == ["0:00 Ранок", "0:30 Ліс", "1:10 Вечір"]
    assert m.chapters(scenes[:2], 60.0) == []  # менше трьох — без таймкодів
    assert m.chapters([m.Chapter(0, "a"), m.Chapter(20, "b"), m.Chapter(40, "c")], 45) == []
    assert m.fmt_ts(3725) == "1:02:05"


def test_description_and_hint():
    d = m.compose_description("Опис", [m.Chapter(0, "a"), m.Chapter(10, "b"), m.Chapter(20, "c")],
                              "https://youtu.be/X", "#казка")
    assert d.index("Повна серія") < d.index("Таймкоди") < d.index("#казка")
    assert m.synthetic_hint("storybook_2d")[0] is False
    assert m.synthetic_hint("photoreal")[0] is True
    assert m.youtube_url("abc", short=True) == "https://youtube.com/shorts/abc"

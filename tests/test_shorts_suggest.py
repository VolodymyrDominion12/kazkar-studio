"""T2: пропозиції фрагментів для Shorts (US-008-01)."""

import itertools

from app.assembly import timeline as tl
from app.shorts.suggest import ShotMeta, suggest


def episode(n: int = 12, dur: float = 5.0, lines_at: set[int] | None = None) -> tl.Resolved:
    """n шотів по dur с; репліки — у шотах із lines_at."""
    lines_at = {2, 3, 4} if lines_at is None else lines_at
    shots = [tl.ShotIn(i, f"S01_SH{i:02d}", dur, take_id=i, take_asset_id=100 + i,
                       take_duration_s=dur,
                       lines=[tl.LineIn(i, f"Репліка {i}", "Їжачок", 2.0, 500 + i, 2.0)]
                       if i in lines_at else [])
             for i in range(1, n + 1)]
    return tl.resolve(tl.sync_state(None, shots), shots, [])


def test_windows_respect_limits_and_do_not_overlap():
    r = episode()
    out = suggest(r, {}, 15, 60)
    assert 3 <= len(out) <= 5
    for c in out:
        assert 15 <= c.duration <= 60
    for a in out:  # перекриття — не більше половини фрагмента
        for b in out:
            if a is not b:
                assert min(a.end, b.end) - max(a.start, b.start) <= min(a.duration, b.duration) / 2
    strict = suggest(r, {}, 15, 20)  # короткі вікна вміщаються без перекриттів
    spans = sorted((c.start, c.end) for c in strict)
    assert len(strict) == 3
    assert all(a[1] <= b[0] + 0.5 for a, b in itertools.pairwise(spans))
    assert out == sorted(out, key=lambda c: -c.score)


def test_dialogue_wins_and_favorites_override():
    r = episode()
    best = suggest(r, {}, 15, 20)[0]
    assert {2, 3, 4} & set(best.shot_ids) and "реплік" in best.reason
    meta = {11: ShotMeta(favorite=True), 12: ShotMeta(favorite=True)}
    best = suggest(r, meta, 15, 20)[0]
    assert {11, 12} <= set(best.shot_ids) and "⭐ 2" in best.reason


def test_cut_line_is_penalized():
    # репліка 2 с на початку кожного шоту; вікно, що починається з середини шоту, неможливе —
    # межі завжди по склейках, тож розрізаних реплік немає
    r = episode(lines_at=set(range(1, 13)))
    assert all("розрізано" not in c.reason for c in suggest(r, {}, 15, 60))
    # довгий шот 80 с із реплікою наприкінці: вікно обрізається до ліміту і ріже репліку
    shots = [tl.ShotIn(1, "S01_SH01", 80.0, take_id=1, take_asset_id=1, take_duration_s=80.0,
                       lines=[tl.LineIn(1, "а" * 400, "Оповідач", 58.0, 9, 70.0)])]
    r = tl.resolve(tl.sync_state(None, shots), shots, [])
    [c] = suggest(r, {}, 15, 60)
    assert c.duration == 60 and "розрізано реплік: 1" in c.reason


def test_short_episode_gives_nothing_and_templates_are_skipped():
    assert suggest(episode(n=2), {}, 15, 60) == []
    shots = [tl.ShotIn(i, f"S{i}", 8.0, take_id=i, take_asset_id=i, take_duration_s=8.0)
             for i in range(1, 4)]
    r = tl.resolve(tl.sync_state(None, shots), shots, [tl.TemplateIn("intro", 900, 10.0)])
    [c] = suggest(r, {}, 15, 30)
    assert c.start == 10.0 and c.end == 34.0  # інтро не входить у фрагмент
    assert c.title.startswith("Фрагмент")

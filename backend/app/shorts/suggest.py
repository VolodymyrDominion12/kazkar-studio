"""US-008-01: пропозиції фрагментів для Shorts — чиста логіка без БД.

Вікна складаються з цілих кліпів тіла серії (склейка — природна межа фрагмента).
Оцінка: мовлення + динаміка (склейки, рух камери) + улюблені шоти − розрізані репліки.
"""

from dataclasses import dataclass, field

from app.assembly.timeline import Resolved, VClip, q

BODY_KINDS = ("take", "animatic", "gap")
MIN_SUGGESTIONS, MAX_SUGGESTIONS = 3, 5
OVERLAP_TOLERANCE_S = 0.5


@dataclass
class ShotMeta:
    favorite: bool = False
    moving_camera: bool = False


@dataclass
class Candidate:
    start: float
    end: float
    score: float
    reason: str
    title: str
    shot_ids: list[int] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def score_window(r: Resolved, clips: list[VClip], start: float, end: float,
                 meta: dict[int, ShotMeta]) -> Candidate:
    dur = max(end - start, 1e-6)
    voices = [a for a in r.audio if a.role == "voice"]
    spoken = sum(_overlap(start, end, a.start, a.start + a.duration) for a in voices) / dur
    inside = [a for a in voices if a.start >= start - 0.05 and a.start + a.duration <= end + 0.05]
    cut = [a for a in voices if a not in inside and _overlap(start, end, a.start,
                                                             a.start + a.duration) > 0.05]
    cuts = len(clips) - 1
    dynamics = min(cuts / dur / 0.4, 1.0)  # склейка кожні 2.5 с — максимум
    lengths = [(_overlap(start, end, c.start, c.start + c.duration), c) for c in clips]
    moving = sum(d for d, c in lengths if meta.get(c.shot_id, ShotMeta()).moving_camera) / dur
    gaps = sum(d for d, c in lengths if c.kind == "gap") / dur
    favs = sum(1 for c in clips if meta.get(c.shot_id, ShotMeta()).favorite)
    score = (2.0 * spoken + 1.0 * dynamics + 0.5 * moving + 2.0 * min(favs, 3)
             - 1.0 * len(cut) - 2.0 * gaps - 0.3 * abs(dur - 30.0) / 30.0)
    parts = [f"реплік: {len(inside)}", f"склейок: {cuts}"]
    if moving >= 0.3:
        parts.append("рух камери")
    if favs:
        parts.append(f"⭐ {favs}")
    if cut:
        parts.append(f"⚠️ розрізано реплік: {len(cut)}")
    first = next((c.text for c in r.subtitles if start - 0.05 <= c.start_s < end), "")
    title = first[:60] if first else f"Фрагмент {start:.0f}–{end:.0f} с"
    return Candidate(round(start, 3), round(end, 3), round(score, 3), " · ".join(parts), title,
                     [c.shot_id for c in clips if c.shot_id is not None])


def suggest(r: Resolved, meta: dict[int, ShotMeta], min_s: float, max_s: float,
            n: int = MAX_SUGGESTIONS) -> list[Candidate]:
    """3–5 найкращих вікон тривалістю [min_s, max_s] (бажано без перекриттів), від найкращого."""
    body = [v for v in r.video if v.shot_id is not None and v.kind in BODY_KINDS]
    cands: list[Candidate] = []
    for i in range(len(body)):
        for j in range(i, len(body)):
            start = body[i].start
            end = body[j].start + body[j].duration
            if end - start > max_s + 1e-6:
                if j > i:
                    break
                end = q(start + max_s)  # один дуже довгий кліп — обрізаємо до ліміту
            if end - start < min_s - 1e-6:
                continue
            cands.append(score_window(r, body[i:j + 1], start, end, meta))
            if end - start >= max_s - 1e-6:
                break
    ranked = sorted(cands, key=lambda c: (-c.score, c.start))
    chosen: list[Candidate] = []
    # 1-й прохід — без перекриттів; якщо вийшло менше трьох — дозволяємо перекриття
    # до половини коротшого з двох фрагментів
    for relaxed in (False, True):
        for c in ranked:
            if len(chosen) >= n or (relaxed and len(chosen) >= MIN_SUGGESTIONS):
                break
            if c in chosen:
                continue
            if all(_overlap(c.start, c.end, o.start, o.end) <=
                   (min(c.duration, o.duration) / 2 if relaxed else OVERLAP_TOLERANCE_S)
                   for o in chosen):
                chosen.append(c)
    return sorted(chosen, key=lambda c: (-c.score, c.start))

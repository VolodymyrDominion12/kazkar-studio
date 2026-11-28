"""Таймінги озвучки: тривалість шоту (FR-003-02) і субтитри SRT (FR-003-05)."""

from dataclasses import dataclass

from app.voice.text import speech_chars

LEAD_IN_S = 0.3  # пауза перед першою реплікою
GAP_S = 0.3  # пауза між репліками
TAIL_S = 0.4  # пауза після останньої
MIN_SHOT_S = 2.0
CHARS_PER_S = 14.0  # оцінка для ще не озвучених реплік


def estimate_line_s(text: str) -> float:
    return round(max(0.8, speech_chars(text) / CHARS_PER_S), 2)


def shot_duration(line_durations: list[float], min_s: float = MIN_SHOT_S) -> float:
    """max(паузи + Σ реплік, мінімум для шоту), округлено вгору до 0.1 с."""
    if not line_durations:
        return min_s
    voiced = LEAD_IN_S + sum(line_durations) + GAP_S * (len(line_durations) - 1) + TAIL_S
    return max(min_s, -(-round(voiced * 100) // 10) / 10)


@dataclass
class Cue:
    start_s: float
    end_s: float
    text: str


@dataclass
class ShotTiming:
    duration_s: float
    lines: list[tuple[str, float | None]]  # (текст, тривалість або None)


def cues(shots: list[ShotTiming]) -> list[Cue]:
    out, t = [], 0.0
    for shot in shots:
        cursor = t + LEAD_IN_S
        for text, dur in shot.lines:
            d = dur if dur is not None else estimate_line_s(text)
            end = min(cursor + d, t + shot.duration_s)
            out.append(Cue(round(cursor, 3), round(max(end, cursor + 0.2), 3), text))
            cursor += d + GAP_S
        t += shot.duration_s
    return out


def _ts(s: float) -> str:
    ms = round(s * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def to_srt(items: list[Cue]) -> str:
    blocks = [f"{i}\n{_ts(c.start_s)} --> {_ts(c.end_s)}\n{c.text}\n"
              for i, c in enumerate(items, 1)]
    return "\n".join(blocks)

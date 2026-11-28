"""Spec 003: нормалізатор (FR-003-01), аудіо (US-003-03), таймінги (FR-003-02), SRT (FR-003-05)."""

import pytest

from app.models import Character
from app.voice import audio
from app.voice.service import parse_dialogue
from app.voice.text import APOSTROPHE, display_text, normalize, speech_chars
from app.voice.timing import ShotTiming, cues, shot_duration, to_srt

A = APOSTROPHE


# --- FR-003-01 ---------------------------------------------------------------------------

@pytest.mark.parametrize(("src", "expected"), [
    ("У мене 5 яблук", f"У мене п{A}ять яблук"),
    ("Мені 21 рік", "Мені двадцять один рік"),
    ("Рік 2026", "Рік дві тисячі двадцять шість"),
    ("Ціна 3,5", "Ціна три кома п" + A + "ять"),
])
def test_numbers_to_words(src, expected):
    assert normalize(src).text == expected


@pytest.mark.parametrize("wrong", ["'", "’", "‘", "`", "´"])
def test_apostrophes_normalized(wrong):
    assert normalize(f"м{wrong}ята сім{wrong}я").text == f"м{A}ята сім{A}я"


def test_quotes_not_touched_outside_words():
    assert normalize("'Привіт'").text == "'Привіт'"


def test_known_tags_kept_and_numbers_inside_tags_untouched():
    n = normalize("[whispers] Тихо, 2 олівці [giggles]")
    assert n.text == "[whispers] Тихо, два олівці [giggles]"
    assert n.warnings == ["Числа замінено словами — перевірте рід і відмінок (напр., «дві хвилинки»)"]
    assert normalize("[whispers] Тихо").warnings == []


def test_unknown_tag_warns_and_tags_stripped_for_models_without_tags():
    n = normalize("[танцює] Ура!", keep_tags=False)
    assert n.text == "Ура!"
    assert "Невідомий аудіотег" in n.warnings[0]


def test_emotion_prepended_as_tag():
    assert normalize("Ой!", emotion="excited").text == "[excited] Ой!"


def test_empty_line_warns():
    assert "Репліка порожня" in normalize("[sighs]").warnings


def test_speech_chars_and_display_text():
    assert speech_chars("[whispers] Привіт") == 6
    assert display_text("[whispers]  У мене 5 яблук") == "У мене 5 яблук"


# --- Мовець із тексту репліки ---------------------------------------------------------------

def _c(i, name):
    return Character(id=i, series_id=1, name=name)


def test_parse_dialogue_speakers():
    hedge, owl = _c(1, "Їжачок"), _c(2, "Сова")
    out = parse_dialogue("**Сова:** Добрий ранок!\nОй, вже ранок!\nНевідомий: Хто тут?",
                         shot_chars=[hedge], series_chars=[hedge, owl])
    assert out == [(owl, "Добрий ранок!"), (hedge, "Ой, вже ранок!"),
                   (hedge, "Невідомий: Хто тут?")]
    assert parse_dialogue("«Привіт»", [], [hedge]) == [(None, "Привіт")]


# --- FR-003-02 ---------------------------------------------------------------------------

def test_shot_duration():
    assert shot_duration([]) == 2.0
    assert shot_duration([0.5]) == 2.0  # мінімум шоту
    assert shot_duration([2.0, 1.5]) == pytest.approx(0.3 + 3.5 + 0.3 + 0.4)
    assert shot_duration([1.234]) == 2.0
    assert shot_duration([3.21]) == pytest.approx(4.0)  # 3.91 → вгору до 0.1


# --- FR-003-05 ---------------------------------------------------------------------------

def test_srt_timings_follow_shot_order():
    srt = to_srt(cues([
        ShotTiming(5.0, []),
        ShotTiming(4.0, [("Ой, вже ранок!", 1.5), ("Доброго дня!", 1.0)]),
    ]))
    assert srt.splitlines()[:3] == ["1", "00:00:05,300 --> 00:00:06,800", "Ой, вже ранок!"]
    assert "00:00:07,100 --> 00:00:08,100" in srt and srt.count(" --> ") == 2


def test_srt_estimates_unvoiced_lines():
    [cue] = cues([ShotTiming(3.0, [("Чотирнадцять!", None)])])
    assert cue.start_s == 0.3 and cue.end_s == pytest.approx(0.3 + 0.93, abs=0.01)


# --- Аудіо (потрібен FFmpeg) ---------------------------------------------------------

def test_probe_duration_of_generated_wav():
    assert audio.probe_duration(audio.tone_wav(1.5)) == pytest.approx(1.5, abs=0.02)


def test_clean_recording_trims_silence_and_outputs_wav():  # US-003-03
    raw = audio.tone_wav(1.0, silence_s=(1.0, 1.5))  # 3.5 с, з них 2.5 с тиші
    cleaned = audio.clean_recording(raw, ".wav")
    assert cleaned[:4] == b"RIFF"
    assert audio.probe_duration(cleaned) == pytest.approx(1.0, abs=0.15)


def test_clean_recording_rejects_silence():
    with pytest.raises(audio.AudioError, match="порожній"):
        audio.clean_recording(audio.tone_wav(0, silence_s=(2.0, 0)), ".wav")


def test_clean_recording_rejects_garbage():
    with pytest.raises(audio.AudioError):
        audio.clean_recording(b"not audio at all", ".mp3")

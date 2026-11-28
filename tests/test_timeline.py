"""T3: таймлайн — узгодження стану, розв'язання, OTIO (FR-007-01), FCPXML і SRT (FR-007-04)."""

import json
import xml.etree.ElementTree as ET

import opentimelineio as otio
import pytest

from app.assembly import timeline as tl


def shots() -> list[tl.ShotIn]:
    return [
        tl.ShotIn(1, "S01_SH01", 4.0, take_id=10, take_asset_id=100, take_duration_s=5.0,
                  lines=[tl.LineIn(1, "Ой, вже ранок!", "Їжачок", 1.2, 500, 1.2)]),
        tl.ShotIn(2, "S01_SH02", 3.0, animatic_asset_id=200),
        tl.ShotIn(3, "S01_SH03", 2.0),
    ]


def test_sync_defaults_trim_to_shot_length():  # US-007-01; spec 006: дубль 5 с для шоту 4 с
    st = tl.sync_state(None, shots())
    assert [c["shot_id"] for c in st["clips"]] == [1, 2, 3]
    assert (st["clips"][0]["in_s"], st["clips"][0]["out_s"]) == (0.0, 4.0)
    assert st["clips"][1]["out_s"] == 3.0


def test_sync_keeps_order_and_trims_resets_on_new_take():
    st = tl.sync_state(None, shots())
    st["clips"].reverse()
    st["clips"][2].update(in_s=0.4, out_s=4.8)  # шот 1
    st = tl.sync_state(st, shots())
    assert [c["shot_id"] for c in st["clips"]] == [3, 2, 1]
    assert (st["clips"][2]["in_s"], st["clips"][2]["out_s"]) == (0.4, 4.8)

    changed = shots()
    changed[0].take_id = 11  # обрали інший дубль
    st2 = tl.sync_state(st, changed)
    assert (st2["clips"][2]["in_s"], st2["clips"][2]["out_s"]) == (0.0, 4.0)


def test_sync_clamps_and_drops_deleted_shots():
    st = tl.sync_state(None, shots())
    st["clips"][0].update(in_s=9, out_s=99)
    st["sfx"] = {"3": {"asset_id": 7}}
    st = tl.sync_state(st, shots()[:2])
    c = st["clips"][0]
    assert c["out_s"] == 5.0 and c["in_s"] == pytest.approx(4.8)
    assert [c["shot_id"] for c in st["clips"]] == [1, 2] and st["sfx"] == {}


def test_resolve_voice_follows_clip_and_trim():
    st = tl.sync_state(None, shots())
    st["clips"][0]["in_s"] = 0.2
    st["clips"] = [st["clips"][1], st["clips"][0], st["clips"][2]]  # шот 1 — другим
    r = tl.resolve(st, shots(), [], "16:9")
    assert [v.kind for v in r.video] == ["animatic", "take", "gap"]
    take = r.video[1]
    assert (take.start, take.source_in, take.duration) == (3.0, 0.2, 3.8)
    [voice] = [a for a in r.audio if a.role == "voice"]
    assert voice.start == pytest.approx(3.0 + 0.32 - 0.2)  # LEAD_IN (8 кадрів) − обрізане
    assert r.subtitles[0].text == "Ой, вже ранок!"
    assert r.duration == pytest.approx(3.0 + 3.8 + 2.0)
    assert any("аніматика" in w for w in r.warnings) and any("чорний" in w for w in r.warnings)


def test_resolve_head_trim_cuts_voice():
    st = tl.sync_state(None, shots())
    st["clips"][0]["in_s"] = 0.8  # репліка починалась на 0.3 с
    r = tl.resolve(st, shots(), [])
    [voice] = [a for a in r.audio if a.role == "voice"]
    assert voice.start == 0.0 and voice.source_in == pytest.approx(0.52)
    assert any("початок репліки" in w for w in r.warnings)


def test_templates_music_sfx():  # FR-007-05, US-007-02
    st = tl.sync_state(None, shots())
    st["music"] = {"asset_id": 300, "duration_s": 3.0, "volume": 0.3}
    st["sfx"] = {"1": {"asset_id": 400, "duration_s": 5.0, "align": "take"}}
    st["clips"][0]["in_s"] = 1.0
    tpls = [tl.TemplateIn("intro", 900, 2.0, True), tl.TemplateIn("endcard", 901, 5.0)]
    r = tl.resolve(st, shots(), tpls, lut_asset_id=0)
    assert [v.kind for v in r.video] == ["intro", "take", "animatic", "gap", "endcard"]
    assert not r.video[0].grade and r.video[-1].still
    assert (r.body_start, r.body_end, r.duration) == (2.0, 10.0, 15.0)
    music = next(a for a in r.audio if a.role == "music")
    assert (music.start, music.duration, music.loop, music.volume) == (2.0, 8.0, True, 0.3)
    sfx = next(a for a in r.audio if a.role == "sfx")
    assert (sfx.start, sfx.source_in, sfx.duration) == (2.0, 1.0, 3.0)  # зсув разом з обрізанням
    assert next(a for a in r.audio if a.role == "template").duration == 2.0


def test_fingerprint_changes_with_edits():
    st = tl.sync_state(None, shots())
    a = tl.fingerprint(tl.resolve(st, shots(), []))
    st["clips"][0]["out_s"] = 3.5
    assert tl.fingerprint(tl.resolve(st, shots(), [])) != a
    st["render"]["grain"] = 0
    assert tl.fingerprint(tl.resolve(tl.sync_state(None, shots()), shots(), [])) == a


def resolved() -> tl.Resolved:
    st = tl.sync_state(None, shots())
    st["music"] = {"asset_id": 300, "duration_s": 20.0}
    return tl.resolve(st, shots(), [tl.TemplateIn("intro", 900, 1.0, True)])


def test_otio_is_valid_for_the_official_library():  # FR-007-01
    r = resolved()
    doc = tl.to_otio(r, "Серія 1", lambda aid: f"media/{aid}.mp4")
    t = otio.adapters.read_from_string(json.dumps(doc), "otio_json")
    assert t.name == "Серія 1"
    kinds = [tr.kind for tr in t.tracks]
    assert kinds[0] == otio.schema.TrackKind.Video and kinds.count("Audio") == 3
    v1 = t.tracks[0]
    assert v1.duration().to_seconds() == pytest.approx(r.duration)
    clips = list(v1.find_clips())
    assert clips[1].media_reference.target_url == "media/100.mp4"
    assert clips[1].source_range.duration.to_seconds() == pytest.approx(4.0)
    voice = next(tr for tr in t.tracks if "Голос" in tr.name)
    gap, clip = voice[0], voice[1]
    assert isinstance(gap, otio.schema.Gap) and gap.duration().to_seconds() == pytest.approx(1.32)
    assert clip.name.startswith("S01_SH01")
    assert t.tracks.markers[0].metadata["kazkar"]["subtitle"] == "Ой, вже ранок!"
    assert t.metadata["kazkar"]["width"] == 1920


def test_overlapping_audio_split_into_lanes():
    a = tl.AClip("voice", 1, 0.0, 2.0)
    b = tl.AClip("voice", 2, 1.0, 2.0)
    c = tl.AClip("voice", 3, 2.0, 1.0)
    lanes = tl._pack([a, b, c])
    assert [[x.asset_id for x in lane] for lane in lanes] == [[1, 3], [2]]


def test_fcpxml_structure():  # FR-007-04
    r = resolved()
    kinds = {100: "video", 200: "video", 900: "video", 300: "audio", 500: "audio"}
    xml = tl.to_fcpxml(r, "Серія 1", lambda aid: f"media/{aid}.x", kinds.__getitem__)
    root = ET.fromstring(xml.split("\n", 2)[2])
    assert root.tag == "fcpxml" and root.get("version") == "1.9"
    assert root.find("resources/format").get("width") == "1920"
    spine = root.find(".//sequence/spine")
    children = list(spine)
    assert [c.tag for c in children] == ["asset-clip", "asset-clip", "asset-clip", "gap"]
    assert children[1].get("offset") == "25/25s" and children[1].get("duration") == "100/25s"
    voice = next(e for e in root.iter("asset-clip") if e.get("lane") == "-1")
    assert voice.get("ref") == "a500" and voice.get("audioRole") == "dialogue"
    assert voice.get("offset") == "8/25s"  # 0.3 с у локальному часі кліпу S01_SH01
    music = next(e for e in root.iter("asset-clip") if e.get("lane") == "-2")
    assert music.find("adjust-volume").get("amount") == "-12.0dB"
    asset = root.find("resources/asset[@id='a100']")
    assert asset.get("hasAudio") == "0" and asset.find("media-rep").get("src") == "media/100.x"
    assert root.find("resources/asset[@id='a900']").get("hasAudio") == "1"


def test_srt():
    srt = tl.to_srt(resolved())
    assert srt.startswith("1\n00:00:01,320 --> 00:00:02,520\nОй, вже ранок!")

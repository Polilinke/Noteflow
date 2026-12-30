from xml.etree import ElementTree as ET

from noteflow.exports import build_midi, build_musicxml


SAMPLE = {
    "tempo_bpm": 120,
    "time_signature": "4/4",
    "key_signature": "G major",
    "notes": [
        {"pitch": 60, "start": 1000, "duration": 500, "velocity": 90, "channel": 0, "articulation": "Staccato"},
        {"pitch": 48, "start": 1000, "duration": 1000, "velocity": 70, "channel": 0},
    ],
    "ties": [],
}


def test_musicxml_contains_piano_staves_key_time_and_articulation():
    root = ET.fromstring(build_musicxml(SAMPLE))
    assert root.tag == "score-partwise"
    assert root.find(".//staves").text == "2"
    assert root.find(".//fifths").text == "1"
    assert root.find(".//beat-type").text == "4"
    assert root.find(".//staccato") is not None
    assert root.find(".//tie") is None


def test_midi_has_valid_header_and_track_chunks():
    midi = build_midi(SAMPLE)
    assert midi[:4] == b"MThd"
    assert midi[14:18] == b"MTrk"
    assert int.from_bytes(midi[4:8], "big") == 6
    assert int.from_bytes(midi[18:22], "big") == len(midi) - 22


def test_midi_includes_note_on_and_note_off():
    midi = build_midi(SAMPLE)
    assert bytes([0x90, 60, 90]) in midi
    assert bytes([0x80, 60, 0]) in midi


def test_musicxml_exports_explicit_dynamic():
    data = dict(SAMPLE)
    data["notes"] = [dict(SAMPLE["notes"][0], dynamic="f")]
    root = ET.fromstring(build_musicxml(data))
    assert root.find(".//dynamics/f") is not None


def test_midi_key_signature_uses_signed_fifths():
    data = dict(SAMPLE)
    data["key_signature"] = "E♭ major"
    midi = build_midi(data)
    assert b"\\xff\\x59\\x02\\xfd\\x00" in midi


def test_musicxml_marks_simultaneous_notes_as_chord_tones():
    data = dict(SAMPLE)
    data["notes"] = [
        {"pitch": 60, "start": 1000, "duration": 500, "velocity": 80},
        {"pitch": 64, "start": 1000, "duration": 500, "velocity": 80},
        {"pitch": 67, "start": 1000, "duration": 500, "velocity": 80},
    ]
    root = ET.fromstring(build_musicxml(data))
    assert len(root.findall(".//chord")) == 2


def test_midi_exports_sustain_pedal_controller_events():
    data = dict(SAMPLE)
    data["pedals"] = [{"time": 1000, "down": True}, {"time": 1500, "down": False}]
    midi = build_midi(data)
    assert bytes([0xB0, 64, 127]) in midi
    assert bytes([0xB0, 64, 0]) in midi


def test_midi_merges_tied_notes_into_one_sustained_note():
    data = dict(SAMPLE)
    data["notes"] = [
        {"pitch": 60, "start": 1000, "duration": 500, "velocity": 80, "channel": 0},
        {"pitch": 60, "start": 1500, "duration": 500, "velocity": 80, "channel": 0},
    ]
    data["ties"] = [[0, 1]]
    midi = build_midi(data)
    # One note-on and one note-off, rather than two repeated attacks.
    assert midi.count(bytes([0x90, 60, 80])) == 1
    assert midi.count(bytes([0x80, 60, 0])) == 1


def test_musicxml_exports_valid_same_pitch_tie():
    data = dict(SAMPLE)
    data["notes"] = [
        {"pitch": 60, "start": 1000, "duration": 500},
        {"pitch": 60, "start": 1500, "duration": 500},
    ]
    data["ties"] = [[0, 1]]
    root = ET.fromstring(build_musicxml(data))
    assert len(root.findall(".//tie")) == 2

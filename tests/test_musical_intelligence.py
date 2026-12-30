from noteflow.musical_intelligence import (
    chord_events, close_note_record, dynamic_from_velocity, recognise_chord,
)


def test_velocity_maps_to_dynamic_markings():
    assert dynamic_from_velocity(1)[0] == "ppp"
    assert dynamic_from_velocity(20)[0] == "pp"
    assert dynamic_from_velocity(40)[0] == "p"
    assert dynamic_from_velocity(56)[0] == "mp"
    assert dynamic_from_velocity(72)[0] == "mf"
    assert dynamic_from_velocity(88)[0] == "f"
    assert dynamic_from_velocity(104)[0] == "ff"
    assert dynamic_from_velocity(120)[0] == "fff"


def test_chord_recognition_handles_root_position_and_inversion():
    assert recognise_chord([60, 64, 67]) == "C"
    assert recognise_chord([64, 67, 72]) == "C"


def test_minor_seventh_chord_is_recognised():
    assert recognise_chord([57, 60, 64, 67]) == "Am7"


def test_chord_events_group_near_simultaneous_notes():
    notes = [
        {"pitch": 60, "start": 1000, "velocity": 70},
        {"pitch": 64, "start": 1030, "velocity": 80},
        {"pitch": 67, "start": 1050, "velocity": 90},
    ]
    events = chord_events(notes)
    assert len(events) == 1
    assert events[0]["label"] == "C"
    assert events[0]["notes"] == 3


def test_chord_grouping_rejects_notes_outside_tolerance():
    notes = [
        {"pitch": 60, "start": 1000},
        {"pitch": 64, "start": 1030},
        {"pitch": 67, "start": 1150},
    ]
    assert chord_events(notes) == []


def test_unrelated_single_notes_are_not_labelled_as_chords():
    assert chord_events([{"pitch": 60, "start": 0}, {"pitch": 62, "start": 1000}]) == []


def test_note_off_closes_oldest_matching_repeated_note():
    notes = [
        {"pitch": 60, "channel": 0, "start": 100, "end": None, "duration": 350},
        {"pitch": 60, "channel": 0, "start": 150, "end": None, "duration": 350},
    ]
    assert close_note_record(notes, 0, 60, 180)
    assert notes[0]["duration"] == 80
    assert notes[0]["end"] == 180
    assert notes[1]["end"] is None


def test_note_off_does_not_close_same_pitch_on_another_channel():
    notes = [
        {"pitch": 60, "channel": 1, "start": 100, "end": None, "duration": 350},
    ]
    assert not close_note_record(notes, 0, 60, 200)
    assert notes[0]["end"] is None


def test_legacy_note_without_channel_defaults_to_channel_zero():
    notes = [{"pitch": 60, "start": 100, "end": None, "duration": 350}]
    assert close_note_record(notes, 0, 60, 160)
    assert notes[0]["duration"] == 60

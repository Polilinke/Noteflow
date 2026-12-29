"""Pitch helpers and lightweight grand-staff geometry."""

NOTE_NAMES = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")


def note_name(midi_note: int) -> str:
    octave = midi_note // 12 - 1
    return f"{NOTE_NAMES[midi_note % 12]}{octave}"


def staff_position(midi_note: int) -> tuple[str, int]:
    """Return (clef, diatonic step from the bottom staff line).

    Treble bottom line is E4 (MIDI 64); bass bottom line is G2 (MIDI 43).
    This initial display uses sharp spellings and is a pitch visualiser, not
    yet a complete engraving engine.
    """
    # Diatonic index in C major; accidentals are represented in the label.
    pitch_class = midi_note % 12
    octave = midi_note // 12 - 1
    semitone_to_degree = {0: 0, 1: 0, 2: 1, 3: 1, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4, 9: 5, 10: 5, 11: 6}
    degree = semitone_to_degree[pitch_class]
    absolute = octave * 7 + degree
    treble_bottom = 4 * 7 + 2  # E4
    bass_bottom = 2 * 7 + 4    # G2
    if midi_note >= 60:
        return "treble", absolute - treble_bottom
    return "bass", absolute - bass_bottom

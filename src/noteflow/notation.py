"""Pitch helpers for treble and bass staff placement."""

NOTE_NAMES = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")
# Diatonic letter and accidental for each chromatic pitch class (sharp spelling).
PITCH_SPELLING = {
    0: ("C", ""), 1: ("C", "♯"), 2: ("D", ""), 3: ("D", "♯"),
    4: ("E", ""), 5: ("F", ""), 6: ("F", "♯"), 7: ("G", ""),
    8: ("G", "♯"), 9: ("A", ""), 10: ("A", "♯"), 11: ("B", ""),
}
LETTERS = ("C", "D", "E", "F", "G", "A", "B")


def note_name(midi_note: int) -> str:
    octave = midi_note // 12 - 1
    return f"{NOTE_NAMES[midi_note % 12]}{octave}"


def note_spelling(midi_note: int) -> tuple[str, str, int]:
    """Return letter, accidental, and octave using consistent sharp spelling."""
    letter, accidental = PITCH_SPELLING[midi_note % 12]
    return letter, accidental, midi_note // 12 - 1


def staff_position(midi_note: int) -> tuple[str, int]:
    """Return clef and diatonic staff steps from the bottom line.

    Treble bottom line is E4; bass bottom line is G2. Middle C is shown
    on the ledger line below treble (a conventional grand-staff split).
    """
    letter, _accidental, octave = note_spelling(midi_note)
    absolute = octave * 7 + LETTERS.index(letter)
    if midi_note >= 60:
        return "treble", absolute - (4 * 7 + LETTERS.index("E"))
    return "bass", absolute - (2 * 7 + LETTERS.index("G"))

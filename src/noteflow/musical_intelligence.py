"""Lightweight musical intelligence helpers for NoteFlow."""
from __future__ import annotations

from collections import defaultdict

DYNAMIC_MARKS = (
    (16, "ppp", "Pianississimo"),
    (32, "pp", "Pianissimo"),
    (48, "p", "Piano"),
    (64, "mp", "Mezzo-piano"),
    (80, "mf", "Mezzo-forte"),
    (96, "f", "Forte"),
    (112, "ff", "Fortissimo"),
    (128, "fff", "Fortississimo"),
)


def dynamic_from_velocity(velocity: int) -> tuple[str, str]:
    """Map MIDI velocity to an approximate dynamic marking."""
    value = max(1, min(127, int(velocity)))
    for threshold, symbol, name in DYNAMIC_MARKS:
        if value < threshold:
            return symbol, name
    return "fff", "Fortississimo"


CHORD_TEMPLATES = {
    "": (0, 4, 7),
    "m": (0, 3, 7),
    "dim": (0, 3, 6),
    "aug": (0, 4, 8),
    "sus2": (0, 2, 7),
    "sus4": (0, 5, 7),
    "6": (0, 4, 7, 9),
    "m6": (0, 3, 7, 9),
    "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11),
    "m7": (0, 3, 7, 10),
    "m7b5": (0, 3, 6, 10),
    "dim7": (0, 3, 6, 9),
    "add9": (0, 2, 4, 7),
    "9": (0, 2, 4, 7, 10),
}
ROOTS = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")


def recognise_chord(pitches: list[int]) -> str | None:
    """Recognise a common chord from a set of MIDI pitches, allowing inversions."""
    pcs = {int(pitch) % 12 for pitch in pitches}
    if len(pcs) < 3:
        return None
    matches: list[tuple[int, int, str]] = []
    for root in range(12):
        intervals = frozenset((pc - root) % 12 for pc in pcs)
        for suffix, template in CHORD_TEMPLATES.items():
            expected = frozenset(template)
            if intervals == expected:
                bass_distance = (min(pitches) % 12 - root) % 12
                matches.append((0 if bass_distance == 0 else 1, root, suffix))
    if not matches:
        return None
    matches.sort()
    _, root, suffix = matches[0]
    return f"{ROOTS[root]}{suffix}"


def chord_events(notes: list[dict], tolerance_ms: int = 75) -> list[dict]:
    """Group notes beginning close together and label recognised chords."""
    ordered = sorted(notes, key=lambda note: int(note.get("start", 0)))
    groups: list[list[dict]] = []
    for note in ordered:
        start = int(note.get("start", 0))
        if not groups or start - int(groups[-1][0].get("start", 0)) > tolerance_ms:
            groups.append([note])
        else:
            groups[-1].append(note)
    result = []
    for group in groups:
        label = recognise_chord([int(note["pitch"]) for note in group])
        if label:
            result.append({"start": int(group[0].get("start", 0)), "label": label,
                           "notes": len(group), "velocity": round(sum(int(n.get("velocity", 64)) for n in group) / len(group))})
    return result


def close_note_record(records: list[dict], channel: int, pitch: int, timestamp_ms: int) -> bool:
    """Close the oldest open note matching MIDI channel and pitch.

    MIDI note-off messages do not carry a unique note-on identifier. FIFO
    matching avoids shortening a newer repeated note when same-pitch notes overlap.
    """
    for note in records:
        if (int(note.get("pitch", -1)) == int(pitch)
                and int(note.get("channel", 0)) == int(channel)
                and note.get("end") is None):
            note["end"] = int(timestamp_ms)
            note["duration"] = max(1, int(timestamp_ms) - int(note["start"]))
            return True
    return False

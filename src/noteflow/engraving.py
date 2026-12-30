"""Small, deterministic engraving helpers used by NoteFlow."""
from __future__ import annotations


def duration_kind(duration_ms: int, beat_ms: float) -> str:
    """Classify a note duration relative to the current quarter-note beat."""
    ratio = max(0.01, int(duration_ms) / max(1.0, float(beat_ms)))
    if ratio >= 3.5:
        return "whole"
    if ratio >= 1.65:
        return "half"
    if ratio >= 0.72:
        return "quarter"
    if ratio >= 0.34:
        return "eighth"
    if ratio >= 0.16:
        return "sixteenth"
    return "thirty-second"


def beam_level(duration_ms: int, beat_ms: float) -> int:
    """Return the number of beams/flags required for a note value."""
    return {"eighth": 1, "sixteenth": 2, "thirty-second": 3}.get(
        duration_kind(duration_ms, beat_ms), 0
    )


def rest_symbol(gap_ms: int, beat_ms: float) -> str:
    """Choose a conventional rest glyph from an estimated silence duration."""
    ratio = max(0.0, int(gap_ms) / max(1.0, float(beat_ms)))
    if ratio >= 3.5:
        return "𝄻"
    if ratio >= 1.65:
        return "𝄼"
    if ratio >= 0.72:
        return "𝄽"
    return "𝄾"


def articulation_glyph(articulation: str) -> str:
    """Return a compact engraving glyph for a selected articulation."""
    return {
        "Staccato": "•",
        "Accent": ">",
        "Tenuto": "—",
        "Marcato": "^",
    }.get(str(articulation), "")


def dynamic_mark(velocity: int, override: str = "Auto") -> str:
    """Return an explicit dynamic override or estimate one from MIDI velocity."""
    if override and override != "Auto":
        return override
    value = max(1, min(127, int(velocity)))
    if value < 16: return "ppp"
    if value < 32: return "pp"
    if value < 48: return "p"
    if value < 64: return "mp"
    if value < 80: return "mf"
    if value < 96: return "f"
    if value < 112: return "ff"
    return "fff"


def grouping_beat_ms(tempo_bpm: int, time_signature: str) -> float:
    """Return the notated beat grouping duration, including compound 6/8-family meters."""
    numerator, denominator = (int(part) for part in time_signature.split("/"))
    quarter_ms = 60000.0 / max(1, int(tempo_bpm))
    if denominator == 8 and numerator in (6, 9, 12):
        return quarter_ms * 1.5
    return quarter_ms * 4 / denominator

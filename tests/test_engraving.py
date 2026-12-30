from noteflow.engraving import (
    articulation_glyph, beam_level, duration_kind, dynamic_mark, rest_symbol,
)


def test_note_duration_classification():
    assert duration_kind(2000, 500) == "whole"
    assert duration_kind(1000, 500) == "half"
    assert duration_kind(500, 500) == "quarter"
    assert duration_kind(250, 500) == "eighth"
    assert duration_kind(125, 500) == "sixteenth"
    assert duration_kind(60, 500) == "thirty-second"


def test_beam_levels_follow_note_value():
    assert beam_level(250, 500) == 1
    assert beam_level(125, 500) == 2
    assert beam_level(60, 500) == 3
    assert beam_level(500, 500) == 0


def test_rest_symbols_follow_silence_length():
    assert rest_symbol(2000, 500) == "𝄻"
    assert rest_symbol(1000, 500) == "𝄼"
    assert rest_symbol(500, 500) == "𝄽"
    assert rest_symbol(200, 500) == "𝄾"


def test_articulation_glyphs():
    assert articulation_glyph("Staccato") == "•"
    assert articulation_glyph("Accent") == ">"
    assert articulation_glyph("Tenuto") == "—"
    assert articulation_glyph("Marcato") == "^"
    assert articulation_glyph("None") == ""


def test_dynamic_override_and_velocity_estimate():
    assert dynamic_mark(72) == "mf"
    assert dynamic_mark(100) == "ff"
    assert dynamic_mark(30, "p") == "p"


def test_compound_metre_uses_dotted_quarter_grouping():
    from noteflow.engraving import grouping_beat_ms

    assert grouping_beat_ms(120, "6/8") == 750
    assert grouping_beat_ms(120, "9/8") == 750
    assert grouping_beat_ms(120, "12/8") == 750
    assert grouping_beat_ms(120, "3/4") == 500
    assert grouping_beat_ms(120, "7/8") == 250

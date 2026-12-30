"""Portable MusicXML and Standard MIDI exporters for NoteFlow."""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET


KEYS = {
    "C major": 0, "G major": 1, "D major": 2, "A major": 3,
    "E major": 4, "B major": 5, "F♯ major": 6, "C♯ major": 7,
    "F major": -1, "B♭ major": -2, "E♭ major": -3, "A♭ major": -4,
    "D♭ major": -5, "G♭ major": -6, "C♭ major": -7,
}
STEP_NAMES = ("C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B")
ALTERS = (0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0)


def _pitch_parts(midi_pitch: int) -> tuple[str, int, int]:
    pitch = max(0, min(127, int(midi_pitch)))
    pc = pitch % 12
    return STEP_NAMES[pc], ALTERS[pc], pitch // 12 - 1


def _note_type(duration_ms: int, beat_ms: float) -> str:
    ratio = max(0.01, duration_ms / max(1.0, beat_ms))
    if ratio >= 3.5: return "whole"
    if ratio >= 1.65: return "half"
    if ratio >= 0.72: return "quarter"
    if ratio >= 0.34: return "eighth"
    if ratio >= 0.16: return "16th"
    return "32nd"


def build_musicxml(data: dict) -> str:
    """Create a two-staff piano MusicXML document from a NoteFlow take."""
    tempo = max(1, int(data.get("tempo_bpm", 120)))
    numerator, denominator = (int(x) for x in str(data.get("time_signature", "4/4")).split("/"))
    beat_ms = 60000.0 / tempo
    divisions = 480
    root = ET.Element("score-partwise", version="4.0")
    part_list = ET.SubElement(root, "part-list")
    score_part = ET.SubElement(part_list, "score-part", id="P1")
    ET.SubElement(score_part, "part-name").text = "Piano"
    part = ET.SubElement(root, "part", id="P1")
    notes = sorted(enumerate(data.get("notes", [])),
                   key=lambda pair: (int(pair[1].get("start", 0)), int(pair[1].get("pitch", 60))))
    origin = min((int(n.get("start", 0)) for _, n in notes), default=0)
    measure_ms = beat_ms * numerator * 4 / denominator
    total_ms = max([int(n.get("start", 0)) + max(1, int(n.get("duration", 350))) for _, n in notes] + [origin + measure_ms])
    measure_count = max(1, int((total_ms - origin + measure_ms - 1) // measure_ms))
    notes_by_index = {index: note for index, note in notes}
    ties = set()
    for pair in data.get("ties", []):
        if len(pair) != 2: continue
        first, second = map(int, pair)
        if first in notes_by_index and second in notes_by_index:
            a, b = notes_by_index[first], notes_by_index[second]
            if (int(a.get("pitch", -1)) == int(b.get("pitch", -2))
                    and int(b.get("start", 0)) > int(a.get("start", 0))):
                ties.add((first, second))
    for measure_index in range(measure_count):
        measure = ET.SubElement(part, "measure", number=str(measure_index + 1))
        if measure_index == 0:
            attrs = ET.SubElement(measure, "attributes")
            ET.SubElement(attrs, "divisions").text = str(divisions)
            key = ET.SubElement(attrs, "key")
            ET.SubElement(key, "fifths").text = str(KEYS.get(data.get("key_signature", "C major"), 0))
            time = ET.SubElement(attrs, "time")
            ET.SubElement(time, "beats").text = str(numerator)
            ET.SubElement(time, "beat-type").text = str(denominator)
            staves = ET.SubElement(attrs, "staves"); staves.text = "2"
            for number, sign, line in ((1, "G", 2), (2, "F", 4)):
                clef = ET.SubElement(attrs, "clef", number=str(number))
                ET.SubElement(clef, "sign").text = sign
                ET.SubElement(clef, "line").text = str(line)
            direction = ET.SubElement(measure, "direction", placement="above")
            direction_type = ET.SubElement(direction, "direction-type")
            metronome = ET.SubElement(direction_type, "metronome")
            ET.SubElement(metronome, "beat-unit").text = "quarter"
            ET.SubElement(metronome, "per-minute").text = str(tempo)
            ET.SubElement(direction, "sound", tempo=str(tempo))
        start_ms = origin + measure_index * measure_ms
        end_ms = start_ms + measure_ms
        selected = [(i, n) for i, n in notes
                    if start_ms <= int(n.get("start", 0)) < end_ms]
        # Use a stable per-staff onset timeline; MusicXML cursor advances with backup.
        by_staff = {1: [], 2: []}
        for index, note in selected:
            staff = 1 if int(note.get("pitch", 60)) >= 60 else 2
            by_staff[staff].append((index, note))
        for staff_number in (1, 2):
            if staff_number == 2 and by_staff[1]:
                backup = ET.SubElement(measure, "backup")
                ET.SubElement(backup, "duration").text = str(int(round(measure_ms / beat_ms * divisions)))
            cursor = 0
            last_onset = None
            for index, note in by_staff[staff_number]:
                offset = int(round((int(note.get("start", 0)) - start_ms) / beat_ms * divisions))
                is_chord_tone = offset == last_onset
                if offset > cursor:
                    forward = ET.SubElement(measure, "forward")
                    ET.SubElement(forward, "duration").text = str(offset - cursor)
                    cursor = offset
                duration_ms = max(1, int(note.get("duration", 350)))
                duration = max(1, int(round(duration_ms / beat_ms * divisions)))
                dynamic = str(note.get("dynamic", "Auto"))
                if dynamic != "Auto":
                    direction = ET.SubElement(measure, "direction", placement="below")
                    direction_type = ET.SubElement(direction, "direction-type")
                    dynamics = ET.SubElement(direction_type, "dynamics")
                    ET.SubElement(dynamics, dynamic)
                    ET.SubElement(direction, "staff").text = str(staff_number)
                element = ET.SubElement(measure, "note")
                if is_chord_tone:
                    ET.SubElement(element, "chord")
                pitch = ET.SubElement(element, "pitch")
                step, alter, octave = _pitch_parts(int(note.get("pitch", 60)))
                ET.SubElement(pitch, "step").text = step
                if alter: ET.SubElement(pitch, "alter").text = str(alter)
                ET.SubElement(pitch, "octave").text = str(octave)
                ET.SubElement(element, "duration").text = str(duration)
                tie_types = []
                for tie_type in ("start", "stop"):
                    if any((a == index if tie_type == "start" else b == index) for a, b in ties):
                        ET.SubElement(element, "tie", type=tie_type)
                        tie_types.append(tie_type)
                ET.SubElement(element, "voice").text = str(staff_number)
                ET.SubElement(element, "type").text = _note_type(duration_ms, beat_ms)
                ET.SubElement(element, "staff").text = str(staff_number)
                articulation = str(note.get("articulation", "None"))
                if tie_types or articulation != "None":
                    notations = ET.SubElement(element, "notations")
                    for tie_type in tie_types:
                        ET.SubElement(notations, "tied", type=tie_type)
                if articulation != "None":
                    if notations is None: notations = ET.SubElement(element, "notations")
                    arts = ET.SubElement(notations, "articulations")
                    tag = {"Staccato": "staccato", "Accent": "accent",
                           "Tenuto": "tenuto", "Marcato": "strong-accent"}.get(articulation)
                    if tag: ET.SubElement(arts, tag)
                if not is_chord_tone:
                    cursor = offset + duration
                last_onset = offset
            if staff_number == 1 and by_staff[1] and by_staff[2]:
                measure_ticks = int(round(measure_ms / beat_ms * divisions))
                if cursor < measure_ticks:
                    forward = ET.SubElement(measure, "forward")
                    ET.SubElement(forward, "duration").text = str(measure_ticks - cursor)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def _vlq(value: int) -> bytes:
    value = max(0, int(value))
    buffer = value & 0x7F
    out = bytearray()
    while value >> 7:
        value >>= 7
        buffer <<= 8
        buffer |= ((value & 0x7F) | 0x80)
    while True:
        out.append(buffer & 0xFF)
        if buffer & 0x80: buffer >>= 8
        else: break
    return bytes(out)


def build_midi(data: dict) -> bytes:
    """Create a format-0 MIDI file, preserving note start/duration and velocity."""
    tempo = max(1, int(data.get("tempo_bpm", 120)))
    micros = int(60_000_000 / tempo)
    ppq = 480
    numerator, denominator = (int(x) for x in str(data.get("time_signature", "4/4")).split("/"))
    fifths = KEYS.get(data.get("key_signature", "C major"), 0)
    events = [(0, b"\xff\x51\x03" + micros.to_bytes(3, "big")),
              (0, b"\xff\x58\x04" + bytes([numerator, denominator.bit_length() - 1, 24, 8])),
              (0, b"\xff\x59\x02" + bytes([fifths & 0xFF, 0]))]
    notes = list(data.get("notes", []))
    origin_candidates = [int(n.get("start", 0)) for n in notes] + [int(p.get("time", 0)) for p in data.get("pedals", [])]
    origin = min(origin_candidates) if origin_candidates else 0
    ties = {}
    for pair in data.get("ties", []):
        if len(pair) != 2: continue
        first, second = map(int, pair)
        if 0 <= first < len(notes) and 0 <= second < len(notes):
            a, b = notes[first], notes[second]
            if (int(a.get("pitch", -1)) == int(b.get("pitch", -2))
                    and int(a.get("channel", 0)) == int(b.get("channel", 0))
                    and int(b.get("start", 0)) > int(a.get("start", 0))):
                ties[first] = second
    incoming = set(ties.values())
    consumed = set()
    for index, note in enumerate(notes):
        if index in incoming or index in consumed:
            continue
        final_note = note
        next_index = ties.get(index)
        while next_index is not None and next_index not in consumed:
            consumed.add(next_index)
            final_note = notes[next_index]
            next_index = ties.get(next_index)
        start_ms = max(0, int(note.get("start", 0)) - origin)
        end_ms = int(final_note.get("start", 0)) + max(1, int(final_note.get("duration", 350)))
        start_tick = int(round(start_ms * tempo * ppq / 60000))
        duration_tick = max(1, int(round(max(1, end_ms - int(note.get("start", 0))) * tempo * ppq / 60000)))
        channel = max(0, min(15, int(note.get("channel", 0))))
        pitch = max(0, min(127, int(note.get("pitch", 60))))
        velocity = max(1, min(127, int(note.get("velocity", 64))))
        events.append((start_tick, bytes([0x90 | channel, pitch, velocity])))
        events.append((start_tick + duration_tick, bytes([0x80 | channel, pitch, 0])))
    for pedal in data.get("pedals", []):
        tick = int(round(max(0, int(pedal.get("time", origin)) - origin) * tempo * ppq / 60000))
        events.append((tick, bytes([0xB0, 64, 127 if pedal.get("down") else 0])))
    events.sort(key=lambda item: (item[0], 0 if item[1][0] & 0xF0 == 0x80 else 1))
    track = bytearray()
    previous = 0
    for tick, message in events:
        track.extend(_vlq(tick - previous)); track.extend(message); previous = tick
    track.extend(b"\x00\xff\x2f\x00")
    return b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq) + b"MTrk" + struct.pack(">I", len(track)) + bytes(track)

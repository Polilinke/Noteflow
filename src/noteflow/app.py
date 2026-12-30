"""PySide6 desktop interface for NoteFlow live notation."""
from __future__ import annotations

import asyncio
import json
import traceback
import time
import uuid
from datetime import datetime
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, QStandardPaths, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush, QAction, QPainterPath, QPdfWriter, QPageSize, QImage
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow, QPushButton,
    QVBoxLayout, QWidget, QScrollArea, QTabWidget, QListWidget, QFileDialog,
    QMessageBox, QInputDialog, QSpinBox, QListWidgetItem,
)

from noteflow.ble_midi import BleMidiConnection, MidiEvent
from noteflow.notation import note_name, note_spelling, staff_position
from noteflow.musical_intelligence import chord_events, dynamic_from_velocity, close_note_record
from noteflow.engraving import articulation_glyph, beam_level, duration_kind, dynamic_mark, grouping_beat_ms, rest_symbol
from noteflow.exports import build_midi, build_musicxml

def app_data_dir() -> Path:
    path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))
    path.mkdir(parents=True, exist_ok=True)
    return path


def library_dir() -> Path:
    path = app_data_dir() / "Sheets"
    path.mkdir(parents=True, exist_ok=True)
    return path


def takes_dir() -> Path:
    path = app_data_dir() / "Takes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json_atomic(path: Path, data: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


class PianoRollView(QWidget):
    """Velocity-aware piano-roll companion sharing the score's original MIDI timing."""
    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict] = []
        self.origin_ms = 0
        self.pixels_per_second = 120.0
        self.setMinimumHeight(520)
        self.setMinimumWidth(1500)
        self.setStyleSheet("background:#000;")

    def set_records(self, records: list[dict], origin_ms: int | None) -> None:
        self.records = [dict(note) for note in records]
        self.origin_ms = int(origin_ms or 0)
        last = max([int(n.get("start", 0)) + int(n.get("duration", 350)) for n in self.records] + [0])
        self.setMinimumWidth(max(1500, 180 + int(max(0, last - self.origin_ms) / 1000 * self.pixels_per_second) + 100))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), Qt.GlobalColor.black)
        left, top, row_height = 100, 35, 8
        p.setFont(QFont("Segoe UI", 8))
        p.setPen(QPen(Qt.GlobalColor.gray, 1))
        for midi in range(108, 20, -1):
            y = top + (108 - midi) * row_height
            pc = midi % 12
            if pc in (1, 3, 6, 8, 10):
                p.fillRect(left, y, self.width() - left, row_height, Qt.GlobalColor.darkGray)
            if midi % 12 == 0:
                p.setPen(QPen(Qt.GlobalColor.gray, 1))
                p.drawText(18, y + 7, note_name(midi))
                p.drawLine(left, y + row_height, self.width(), y + row_height)
            else:
                p.setPen(QPen(Qt.GlobalColor.darkGray, 0.5))
                p.drawLine(left, y + row_height, self.width(), y + row_height)
        last = max([int(n.get("start", 0)) + int(n.get("duration", 350)) for n in self.records] + [self.origin_ms + 1000])
        for second in range(0, max(2, int((last - self.origin_ms) / 1000) + 2)):
            x = left + int(second * self.pixels_per_second)
            p.setPen(QPen(Qt.GlobalColor.gray, 0.8))
            p.drawLine(x, top, x, top + 88 * row_height)
            p.drawText(x + 3, 20, f"{second}s")
        for note in self.records:
            start = int(note.get("start", self.origin_ms))
            duration = max(60, int(note.get("duration", 350)))
            x = left + int((start - self.origin_ms) / 1000 * self.pixels_per_second)
            width = max(5, int(duration / 1000 * self.pixels_per_second))
            y = top + (108 - int(note.get("pitch", 60))) * row_height + 1
            velocity = max(1, min(127, int(note.get("velocity", 64))))
            # Velocity controls bar opacity, keeping the piano roll readable
            # while making softer and stronger MIDI attacks visibly distinct.
            velocity_color = QColor(0, 190, 220, 75 + int(velocity * 180 / 127))
            p.setPen(QPen(velocity_color, 1))
            p.setBrush(QBrush(velocity_color))
            p.drawRoundedRect(x, y, width, row_height - 2, 2, 2)
            if width > 48:
                p.setPen(QPen(Qt.GlobalColor.white, 1))
                p.drawText(x + 3, y + 7, f"{note_name(int(note.get('pitch', 60)))} · {velocity}")
        p.end()


class StaffView(QWidget):
    note_selected = Signal(int, object)
    """Scrollable black-page grand staff with timed notes and pedal markings."""
    def __init__(self) -> None:
        super().__init__()
        self.SYSTEM_HEIGHT = 220
        self.SYSTEM_WIDTH = 1000
        self.setMinimumHeight(self.SYSTEM_HEIGHT * 3 + 35)
        self.setMinimumWidth(900)
        self.last_auto_scroll_system = 0
        self.records: list[dict] = []
        self.pedals: list[dict] = []
        self.markers: list[dict] = []
        self.ties: list[list[int]] = []
        self.pending_tie_start: int | None = None
        self.paused = False
        self.origin_ms: int | None = None
        self.pixels_per_second = 120.0
        self.tempo_bpm = 120
        self.time_signature = "4/4"
        self.quantisation = "None"
        self.key_signature = "C major"
        self.auto_rests = True
        self.selected_index: int | None = None
        self.drag_anchor = None
        self.setMouseTracking(True)
        self.setStyleSheet("background:#000;")

    def clear(self) -> None:
        self.records.clear(); self.pedals.clear(); self.markers.clear(); self.ties.clear(); self.pending_tie_start = None; self.origin_ms = None; self.selected_index = None
        self.last_auto_scroll_system = 0; self.setMinimumHeight(self.SYSTEM_HEIGHT * 3 + 35); self.update()

    def load_data(self, data: dict) -> None:
        self.records = list(data.get("notes", []))
        self.pedals = list(data.get("pedals", []))
        self.markers = list(data.get("markers", []))
        self.ties = [list(pair) for pair in data.get("ties", []) if isinstance(pair, (list, tuple)) and len(pair) == 2]
        self.pending_tie_start = None
        self.last_auto_scroll_system = 0
        self.tempo_bpm = int(data.get("tempo_bpm", 120))
        self.time_signature = data.get("time_signature", "4/4")
        self.quantisation = data.get("quantisation", "None")
        self.key_signature = data.get("key_signature", "C major")
        times = [n.get("start", 0) for n in self.records] + [p.get("time", 0) for p in self.pedals]
        self.origin_ms = min(times) if times else None
        self._resize_for_content(); self.update()

    def system_duration_ms(self) -> int:
        usable_width = max(620, self.width() - 190)
        return max(4500, int(usable_width / self.pixels_per_second * 1000))

    def system_index(self, timestamp_ms: int) -> int:
        origin = self.origin_ms or 0
        return max(0, int(max(0, timestamp_ms - origin) // self.system_duration_ms()))

    def score_position(self, timestamp_ms: int) -> tuple[int, int, int]:
        origin = self.origin_ms or 0
        elapsed = max(0, int(timestamp_ms) - origin)
        duration = self.system_duration_ms()
        system = elapsed // duration
        within = elapsed % duration
        x = 145 + int(within / 1000 * self.pixels_per_second)
        return x, int(system), int(system * self.SYSTEM_HEIGHT)

    def _resize_for_content(self) -> None:
        last = max([int(n.get("start", 0)) + int(n.get("duration", 350)) for n in self.records] + [int(p.get("time", 0)) for p in self.pedals] + [self.origin_ms or 0])
        systems = self.system_index(last) + 1
        self.setMinimumHeight(max(self.SYSTEM_HEIGHT * 3 + 35, systems * self.SYSTEM_HEIGHT + 35))
        self.setMinimumWidth(900)

    def add_event(self, event: MidiEvent) -> None:
        if event.kind == "sustain_on":
            self.pedals.append({"time": event.timestamp_ms, "down": True})
        elif event.kind == "sustain_off":
            self.pedals.append({"time": event.timestamp_ms, "down": False})
        elif event.kind == "note_on":
            self.records.append({
                "pitch": event.note, "channel": event.channel,
                "velocity": event.velocity, "start": event.timestamp_ms,
                "duration": 350, "end": None,
            })
        elif event.kind == "note_off":
            close_note_record(self.records, event.channel, event.note, event.timestamp_ms)
        if self.origin_ms is None:
            self.origin_ms = event.timestamp_ms
        self._resize_for_content(); self.update()

    def _note_screen_position(self, note: dict) -> tuple[int, int]:
        origin = self.origin_ms or 0
        beat_ms = 60000 / max(1, self.tempo_bpm)
        step = {"None": 0, "1/4": beat_ms, "1/8": beat_ms / 2, "1/16": beat_ms / 4, "1/32": beat_ms / 8}[self.quantisation]
        start = int(note["start"])
        if step:
            start = origin + int(round((start - origin) / step) * step)
        x, system, offset = self.score_position(start)
        # Match the collision-avoidance spacing used by paintEvent so selection
        # hit-testing and tie endpoints stay aligned with the visible noteheads.
        onset_times = sorted({
            origin + int(round((int(item["start"]) - origin) / step) * step) if step else int(item["start"])
            for item in self.records
            if self.system_index(origin + int(round((int(item["start"]) - origin) / step) * step) if step else int(item["start"])) == system
        })
        previous = -10_000
        for onset in onset_times:
            original_x = self.score_position(onset)[0]
            adjusted_x = max(original_x, previous + 22)
            if onset == start:
                x = adjusted_x
                break
            previous = adjusted_x
        clef, staff_step = staff_position(int(note["pitch"]))
        top = 45 if clef == "treble" else 145
        return x, int(offset + top + 48 - staff_step * 6)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        best = None
        best_distance = 18 ** 2
        for index, note in enumerate(self.records):
            x, y = self._note_screen_position(note)
            distance = (event.position().x() - x) ** 2 + (event.position().y() - y) ** 2
            if distance < best_distance:
                best, best_distance = index, distance
        self.selected_index = best
        if best is not None:
            note = self.records[best]
            self.drag_anchor = (event.position().toPoint(), int(note["start"]), int(note["pitch"]))
            self.note_selected.emit(best, dict(note))
        else:
            self.drag_anchor = None
            self.note_selected.emit(-1, {})
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.selected_index is None or self.drag_anchor is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        point, original_start, original_pitch = self.drag_anchor
        dx = event.position().x() - point.x()
        dy = event.position().y() - point.y()
        note = self.records[self.selected_index]
        note["start"] = max(0, original_start + int(dx / self.pixels_per_second * 1000))
        note["pitch"] = max(21, min(108, original_pitch - int(round(dy / 6))))
        if note.get("end") is not None:
            note["end"] = note["start"] + int(note.get("duration", 350))
        self._prune_invalid_ties()
        self._resize_for_content()
        self.note_selected.emit(self.selected_index, dict(note))
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self.drag_anchor = None
        super().mouseReleaseEvent(event)

    def update_selected_note(self, pitch: int, duration: int, articulation: str = "None", dynamic: str = "Auto") -> None:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return
        self.records[self.selected_index]["pitch"] = max(21, min(108, pitch))
        self.records[self.selected_index]["duration"] = max(50, duration)
        self.records[self.selected_index]["articulation"] = articulation
        self.records[self.selected_index]["dynamic"] = dynamic
        if self.records[self.selected_index].get("end") is not None:
            self.records[self.selected_index]["end"] = self.records[self.selected_index]["start"] + self.records[self.selected_index]["duration"]
        self._prune_invalid_ties()
        self._resize_for_content()
        self.note_selected.emit(self.selected_index, dict(self.records[self.selected_index]))
        self.update()

    def delete_selected_note(self) -> None:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return
        deleted = self.selected_index
        del self.records[deleted]
        adjusted = []
        for first, second in self.ties:
            if deleted in (first, second):
                continue
            adjusted.append([first - (first > deleted), second - (second > deleted)])
        self.ties = adjusted
        if self.pending_tie_start is not None:
            if self.pending_tie_start == deleted:
                self.pending_tie_start = None
            elif self.pending_tie_start > deleted:
                self.pending_tie_start -= 1
        self.selected_index = None
        self._resize_for_content()
        self.note_selected.emit(-1, {})
        self.update()

    def start_tie(self) -> bool:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return False
        self.pending_tie_start = self.selected_index
        return True

    def finish_tie(self) -> tuple[bool, str]:
        first = self.pending_tie_start
        second = self.selected_index
        if first is None:
            return False, "Select the first note, then choose Start tie."
        if second is None or not 0 <= second < len(self.records):
            return False, "Select the next note to complete the tie."
        if first == second:
            return False, "Choose a different note to complete the tie."
        a, b = self.records[first], self.records[second]
        if int(a["pitch"]) != int(b["pitch"]):
            return False, "A tie must connect notes of exactly the same pitch."
        if int(b["start"]) <= int(a["start"]):
            return False, "The second note must occur after the first note."
        if [first, second] in self.ties:
            self.pending_tie_start = None
            return False, "Those notes are already tied."
        if any(existing_first == first for existing_first, _ in self.ties):
            return False, "The first note already has an outgoing tie."
        if any(existing_second == second for _, existing_second in self.ties):
            return False, "The second note already has an incoming tie."
        self.ties.append([first, second])
        self.pending_tie_start = None
        self.update()
        return True, "Tie added."

    def cancel_tie(self) -> None:
        self.pending_tie_start = None
        self.update()

    def remove_tie_for_selected_note(self) -> bool:
        if self.selected_index is None:
            return False
        before = len(self.ties)
        self.ties = [pair for pair in self.ties if self.selected_index not in pair]
        if len(self.ties) != before:
            self.update()
            return True
        return False

    def _measure_duration_ms(self) -> float:
        numerator, denominator = (int(part) for part in self.time_signature.split("/"))
        return 60000.0 / max(1, self.tempo_bpm) * numerator * 4 / denominator

    def system_duration_ms(self) -> int:
        # Wrap only after complete measures, never halfway through a bar.
        measure_ms = self._measure_duration_ms()
        usable_width = max(500, self.width() - 190)
        measure_width = measure_ms / 1000.0 * self.pixels_per_second
        bars_per_system = max(1, int(usable_width // max(1.0, measure_width)))
        return max(1, int(round(bars_per_system * measure_ms)))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), Qt.GlobalColor.black)
        white = QPen(Qt.GlobalColor.white, 1.35)
        left, gap = 95, 12
        beat_ms = 60000.0 / max(1, self.tempo_bpm)
        measure_ms = self._measure_duration_ms()
        origin = self.origin_ms or 0
        last_time = max(
            [int(n.get("start", 0)) + int(n.get("duration", 350)) for n in self.records]
            + [int(v.get("time", 0)) for v in self.pedals + self.markers]
            + [origin]
        )
        system_duration = self.system_duration_ms()
        system_count = max(3, self.system_index(last_time) + 1)
        key_order = {
            "C major": ("", 0), "G major": ("♯", 1), "D major": ("♯", 2),
            "A major": ("♯", 3), "E major": ("♯", 4), "B major": ("♯", 5),
            "F♯ major": ("♯", 6), "C♯ major": ("♯", 7), "F major": ("♭", 1),
            "B♭ major": ("♭", 2), "E♭ major": ("♭", 3), "A♭ major": ("♭", 4),
            "D♭ major": ("♭", 5), "G♭ major": ("♭", 6), "C♭ major": ("♭", 7),
        }
        accidental, key_count = key_order.get(self.key_signature, ("", 0))
        for system in range(system_count):
            offset = system * self.SYSTEM_HEIGHT
            treble_top, bass_top = offset + 45, offset + 145
            right = max(left + 500, self.width() - 35)
            p.setPen(white)
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(22, offset + 20, f"NOTEFLOW  /  SYSTEM {system + 1}  /  {self.time_signature}")
            for top in (treble_top, bass_top):
                for line in range(5):
                    p.drawLine(left, top + line * gap, right, top + line * gap)
            p.setFont(QFont("Segoe UI Symbol", 31))
            p.drawText(28, treble_top + 42, "𝄞")
            p.drawText(28, bass_top + 42, "𝄢")
            if key_count:
                p.setFont(QFont("Segoe UI Symbol", 14))
                positions = [3, 0, 4, 1, 5, 2, 6] if accidental == "♯" else [6, 2, 5, 1, 4, 0, 3]
                for i in range(key_count):
                    for staff_top in (treble_top, bass_top):
                        p.drawText(115 + i * 13, int(staff_top + 53 - positions[i] * gap / 2), accidental)
            p.setPen(QPen(Qt.GlobalColor.white, 0.8))
            bar_time = origin + system * system_duration
            while bar_time < origin + (system + 1) * system_duration:
                x, _, _ = self.score_position(int(bar_time))
                if x >= 145:
                    p.drawLine(x, treble_top, x, bass_top + 48)
                bar_time += measure_ms
            p.setPen(QPen(Qt.GlobalColor.darkGray, 1, Qt.PenStyle.DashLine))
            p.drawLine(0, offset + self.SYSTEM_HEIGHT - 5, self.width(), offset + self.SYSTEM_HEIGHT - 5)

        quantise_step = {"None": 0, "1/4": beat_ms, "1/8": beat_ms / 2, "1/16": beat_ms / 4, "1/32": beat_ms / 8}.get(self.quantisation, 0)
        def snapped(value: int) -> int:
            return origin + int(round((value - origin) / quantise_step) * quantise_step) if quantise_step else value

        grouped: dict[tuple[int, int, str], list[dict]] = defaultdict(list)
        for index, note in enumerate(self.records):
            start_time = snapped(int(note["start"]))
            x, system, offset = self.score_position(start_time)
            clef, step = staff_position(int(note["pitch"]))
            top = 45 if clef == "treble" else 145
            y = int(offset + top + 48 - step * gap / 2)
            grouped[(system, x, clef)].append({**note, "_index": index, "_x": x, "_y": y, "_step": step, "_time": start_time})

        # Enforce a small visual gap between distinct onset groups. Timing data
        # remains untouched; this is a display-only collision-avoidance pass.
        dynamic_changes: set[int] = set()
        previous_dynamic: dict[int, str] = {}
        for note_index, note in sorted(enumerate(self.records), key=lambda pair: int(pair[1].get("start", 0))):
            note_time = snapped(int(note["start"]))
            note_system = self.system_index(note_time)
            mark = dynamic_mark(int(note.get("velocity", 64)), str(note.get("dynamic", "Auto")))
            if str(note.get("dynamic", "Auto")) != "Auto" or previous_dynamic.get(note_system) != mark:
                dynamic_changes.add(note_index)
            previous_dynamic[note_system] = mark

        spaced_groups: dict[tuple[int, int, str], list[dict]] = {}
        for system in {key[0] for key in grouped}:
            onset_x = sorted({key[1] for key in grouped if key[0] == system})
            adjusted = {}
            previous = -10_000
            for original_x in onset_x:
                adjusted[original_x] = max(original_x, previous + 22)
                previous = adjusted[original_x]
            for key, chord_notes in list(grouped.items()):
                if key[0] != system:
                    continue
                new_x = adjusted[key[1]]
                for note in chord_notes:
                    note["_x"] = new_x
                new_key = (key[0], new_x, key[2])
                spaced_groups.setdefault(new_key, []).extend(chord_notes)
        grouped = spaced_groups

        beam_groups: dict[tuple[int, str, int], list[dict]] = defaultdict(list)
        for (system, x, clef), chord in grouped.items():
            offset = system * self.SYSTEM_HEIGHT
            top = offset + (45 if clef == "treble" else 145)
            average = sum(note["_step"] for note in chord) / len(chord)
            stem_up = average <= 2
            stem_note = min(chord, key=lambda note: note["_y"]) if stem_up else max(chord, key=lambda note: note["_y"])
            stem_y = stem_note["_y"] - 3 if stem_up else stem_note["_y"] + 3
            stem_x = x + (6 if stem_up else -6)
            end_y = stem_y + (-31 if stem_up else 31)
            longest = max(int(note.get("duration", 350)) for note in chord)
            kind = duration_kind(longest, beat_ms)
            # Seconds in a chord need offset noteheads to remain individually visible.
            ordered_chord = sorted(chord, key=lambda note: note["_y"])
            for chord_index, note in enumerate(ordered_chord):
                previous_step = ordered_chord[chord_index - 1]["_step"] if chord_index else None
                next_step = ordered_chord[chord_index + 1]["_step"] if chord_index + 1 < len(ordered_chord) else None
                note["_draw_x"] = x + (8 if previous_step is not None and abs(note["_step"] - previous_step) == 1 else
                                       -8 if next_step is not None and abs(note["_step"] - next_step) == 1 else 0)
            for note in chord:
                y = note["_y"]
                draw_x = note.get("_draw_x", x)
                if y < top or y > top + 48:
                    ledger_y = top + 48 - round(note["_step"] / 2) * gap
                    p.setPen(white)
                    p.drawLine(draw_x - 11, ledger_y, draw_x + 11, ledger_y)
                _letter, accidental_note, _octave = note_spelling(int(note["pitch"]))
                if accidental_note:
                    p.setFont(QFont("Segoe UI Symbol", 13))
                    p.setPen(white)
                    p.drawText(draw_x - 20, y + 5, accidental_note)
                selected = int(note["_index"]) == self.selected_index
                color = Qt.GlobalColor.cyan if selected else Qt.GlobalColor.white
                p.setPen(QPen(color, 2 if selected else 1))
                p.setBrush(QBrush(color))
                p.save()
                p.translate(draw_x, y)
                p.rotate(-18)
                if kind in ("whole", "half"):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                else:
                    p.setBrush(QBrush(color))
                p.drawEllipse(-8, -5, 16, 10)
                p.restore()
                articulation = articulation_glyph(str(note.get("articulation", "None")))
                if articulation:
                    p.setFont(QFont("Segoe UI Symbol", 12, QFont.Weight.Bold))
                    p.setPen(white)
                    p.drawText(draw_x - 5, y - 12, articulation)
                if int(note["_index"]) in dynamic_changes:
                    p.setFont(QFont("Times New Roman", 12, QFont.Weight.Bold))
                    p.setPen(white)
                    p.drawText(draw_x - 10, y + 20,
                               dynamic_mark(int(note.get("velocity", 64)), str(note.get("dynamic", "Auto"))))
            if kind != "whole":
                p.setPen(QPen(Qt.GlobalColor.white, 1.4))
                p.drawLine(stem_x, stem_y, stem_x, end_y)
            level = beam_level(longest, beat_ms)
            if level:
                beat_slot = int(max(0, chord[0]["_time"] - origin) // grouping_beat_ms(self.tempo_bpm, self.time_signature))
                beam_groups[(system, clef, beat_slot)].append({
                    "x": stem_x, "y": end_y, "up": stem_up,
                    "duration": longest, "level": level, "time": chord[0]["_time"],
                })

        # Split beam groups at large timing gaps. Secondary and tertiary beams
        # are drawn only between notes that actually need those beam levels.
        for raw_group in beam_groups.values():
            raw_group.sort(key=lambda item: item["time"])
            segments: list[list[dict]] = []
            for item in raw_group:
                if not segments or item["time"] - segments[-1][-1]["time"] > grouping_beat_ms(self.tempo_bpm, self.time_signature) * 0.65:
                    segments.append([item])
                else:
                    segments[-1].append(item)
            for beam_group in segments:
                beam_group.sort(key=lambda item: item["x"])
                if len(beam_group) >= 2 and len({item["up"] for item in beam_group}) == 1:
                    first, last = beam_group[0], beam_group[-1]
                    p.setPen(QPen(Qt.GlobalColor.white, 5))
                    p.drawLine(first["x"], first["y"], last["x"], last["y"])
                    max_level = max(item["level"] for item in beam_group)
                    for beam_number in range(2, max_level + 1):
                        eligible = [item for item in beam_group if item["level"] >= beam_number]
                        shift = (7 if first["up"] else -7) * (beam_number - 1)
                        p.setPen(QPen(Qt.GlobalColor.white, 2))
                        for left_item, right_item in zip(eligible, eligible[1:]):
                            p.drawLine(left_item["x"], left_item["y"] + shift,
                                       right_item["x"], right_item["y"] + shift)
                        if len(eligible) == 1:
                            lone = eligible[0]
                            direction = 1 if lone["up"] else -1
                            p.drawLine(lone["x"], lone["y"] + shift,
                                       lone["x"] + 10, lone["y"] + shift + direction * 7)
                else:
                    for item in beam_group:
                        direction = 1 if item["up"] else -1
                        p.setPen(QPen(Qt.GlobalColor.white, 1.4))
                        for flag in range(item["level"]):
                            shift = (7 if item["up"] else -7) * flag
                            p.drawLine(item["x"], item["y"] + shift,
                                       item["x"] + 10, item["y"] + shift + direction * 7)

        for first_index, second_index in self.ties:
            if not (0 <= first_index < len(self.records) and 0 <= second_index < len(self.records)):
                continue
            first_note, second_note = self.records[first_index], self.records[second_index]
            x1, y1 = self._note_screen_position(first_note)
            x2, y2 = self._note_screen_position(second_note)
            if (y2, x2) <= (y1, x1):
                continue
            stem_up = staff_position(int(first_note["pitch"]))[1] <= 2
            arc = 22 if stem_up else -22
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(Qt.GlobalColor.cyan if self.selected_index in (first_index, second_index) else Qt.GlobalColor.white, 1.8))
            if self.system_index(int(first_note["start"])) == self.system_index(int(second_note["start"])):
                path = QPainterPath()
                path.moveTo(x1 + 7, y1 + (2 if stem_up else -2))
                path.cubicTo(x1 + 35, y1 + arc, x2 - 35, y2 + arc, x2 - 7, y2 + (2 if stem_up else -2))
                p.drawPath(path)
            else:
                # A tie crossing a system break is engraved as two continuation
                # arcs, rather than one long diagonal curve through the page.
                first_right = max(160, self.width() - 48)
                first_path = QPainterPath()
                first_path.moveTo(x1 + 7, y1 + (2 if stem_up else -2))
                first_path.cubicTo(x1 + 35, y1 + arc, first_right - 35, y1 + arc, first_right, y1 + (2 if stem_up else -2))
                p.drawPath(first_path)
                second_path = QPainterPath()
                second_path.moveTo(150, y2 + (2 if stem_up else -2))
                second_path.cubicTo(185, y2 + arc, x2 - 35, y2 + arc, x2 - 7, y2 + (2 if stem_up else -2))
                p.drawPath(second_path)

        intervals = sorted((int(n["start"]), int(n.get("end") or (n["start"] + n.get("duration", 350)))) for n in self.records)
        merged = []
        for start_time, end_time in intervals:
            if merged and start_time <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end_time))
            else:
                merged.append((start_time, end_time))
        if self.auto_rests:
            p.setPen(white)
            p.setFont(QFont("Segoe UI Symbol", 18))
            for (_, previous_end), (next_start, _) in zip(merged, merged[1:]):
                if next_start - previous_end < beat_ms * 0.35 or self.system_index(previous_end) != self.system_index(next_start):
                    continue
                x, _, offset = self.score_position(previous_end)
                gap_ms = next_start - previous_end
                p.drawText(x, offset + 79, rest_symbol(gap_ms, beat_ms))

        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        for marker in self.markers:
            mx, _, offset = self.score_position(int(marker.get("time", origin)))
            p.setPen(QPen(Qt.GlobalColor.cyan, 1.2, Qt.PenStyle.DashLine))
            p.drawLine(mx, offset + 25, mx, offset + 205)
            p.setPen(QPen(Qt.GlobalColor.cyan, 1))
            p.drawText(mx + 4, offset + 35, str(marker.get("label", "Section")))

        pedal_down = None
        p.setPen(QPen(Qt.GlobalColor.white, 1.2))
        p.setFont(QFont("Times New Roman", 13, QFont.Weight.Bold))
        for pedal in sorted(self.pedals, key=lambda value: value["time"]):
            x, system, offset = self.score_position(int(pedal["time"]))
            if pedal["down"]:
                pedal_down = (x, system, offset)
                p.drawText(x, offset + 207, "Ped.")
            elif pedal_down is not None:
                px, previous_system, previous_offset = pedal_down
                if previous_system == system:
                    p.drawLine(px + 2, previous_offset + 212, x - 3, offset + 212)
                p.drawText(x - 2, offset + 207, "*")
                pedal_down = None
        if pedal_down is not None:
            px, previous_system, previous_offset = pedal_down
            p.drawLine(px + 2, previous_offset + 212, min(self.width() - 20, px + 180), previous_offset + 212)
        p.end()

class MidiWorker(QThread):
    status = Signal(str); devices = Signal(object); note = Signal(object); error = Signal(str)
    def __init__(self) -> None:
        super().__init__(); self.loop = None; self.connection = None; self._command = None; self._connect_task = None
    def run(self) -> None: asyncio.run(self._main())
    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop(); self._command = asyncio.Queue()
        self.connection = BleMidiConnection(self.note.emit, self.status.emit)
        while True:
            command, value = await self._command.get()
            try:
                if command == "scan":
                    self.devices.emit(await self.connection.scan()); self.status.emit("Scan complete. Select your RP107 MIDI device.")
                elif command == "connect":
                    if self._connect_task and not self._connect_task.done(): self.status.emit("Already connecting or connected.")
                    else: self._connect_task = asyncio.create_task(self._connect(value))
                elif command == "disconnect": await self.connection.disconnect()
                elif command == "stop": await self.connection.disconnect(); break
            except Exception as exc:
                traceback.print_exc(); self.error.emit(f"{type(exc).__name__}: {exc}")
    async def _connect(self, address: str) -> None:
        try: await self.connection.connect(address)
        except Exception as exc:
            print(f"NoteFlow Bluetooth connection error: {type(exc).__name__}: {exc}", flush=True); traceback.print_exc(); self.error.emit(f"{type(exc).__name__}: {exc}")
    def send(self, command: str, value=None) -> None:
        if self.loop and self._command: asyncio.run_coroutine_threadsafe(self._command.put((command, value)), self.loop)

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__(); self.setWindowTitle("NoteFlow — Live Piano Transcription"); self.resize(1250, 980); self.setMinimumSize(900, 760)
        self.worker = MidiWorker(); self.worker.status.connect(self.set_status); self.worker.devices.connect(self.show_devices); self.worker.note.connect(self.show_note); self.worker.error.connect(self.show_error); self.worker.start()
        self.paused = False; self.pending: dict[tuple[int, int], list[int]] = {}; self.count = 0
        self.recording_active = False; self.count_in_remaining = 0; self.recording_started_at: float | None = None
        self.current_take_id: str | None = None; self.current_take_title = "Untitled take"
        self.take_started_iso: str | None = None; self.take_elapsed_ms = 0; self.last_event_timestamp_ms: int | None = None
        self.recovery_path = takes_dir() / "_recovery.json"
        self.autosave_timer = QTimer(self); self.autosave_timer.setInterval(2000); self.autosave_timer.timeout.connect(self.autosave_current_take)
        self.count_in_timer = QTimer(self); self.count_in_timer.timeout.connect(self.count_in_tick)
        self.metronome_timer = QTimer(self); self.metronome_timer.timeout.connect(self.metronome_tick)
        self.elapsed_timer = QTimer(self); self.elapsed_timer.setInterval(250); self.elapsed_timer.timeout.connect(self.update_recording_time)
        self.tempo_bpm = 120; self.time_signature = "4/4"; self.quantisation = "None"; self.key_signature = "C major"; self.auto_rests = True
        root = QWidget(); root.setStyleSheet("QWidget{background:#080808;color:#f5f5f5;font-family:'Segoe UI';} QLabel#muted{color:#aaa;} QPushButton,QComboBox,QListWidget{background:#191919;color:#fff;border:1px solid #555;border-radius:6px;padding:8px;} QPushButton:hover{background:#303030;} QTabWidget::pane{border:1px solid #333;}")
        outer = QVBoxLayout(root); outer.setContentsMargins(22,18,22,18)
        title = QLabel("NoteFlow"); title.setStyleSheet("font-size:28px;font-weight:700;")
        outer.addWidget(title); outer.addWidget(QLabel("Live grand-staff transcription · Roland RP107"))
        self.tabs = QTabWidget(); outer.addWidget(self.tabs, 1)
        live = QWidget(); ll = QVBoxLayout(live)
        controls = QHBoxLayout(); self.scan_button = QPushButton("Scan for piano"); self.scan_button.clicked.connect(lambda: self.worker.send("scan"))
        self.device_box = QComboBox(); self.device_box.setMinimumWidth(260); self.connect_button = QPushButton("Connect"); self.connect_button.clicked.connect(self.connect_device)
        self.disconnect_button = QPushButton("Disconnect"); self.disconnect_button.clicked.connect(lambda: self.worker.send("disconnect"))
        self.pause_button = QPushButton("Pause writing"); self.pause_button.clicked.connect(self.toggle_pause)
        self.tempo_box = QSpinBox(); self.tempo_box.setRange(40, 240); self.tempo_box.setValue(120); self.tempo_box.setSuffix(" BPM"); self.tempo_box.valueChanged.connect(self.set_tempo)
        self.time_signature_box = QComboBox(); self.time_signature_box.addItems(["2/4", "3/4", "4/4", "5/4", "6/8", "7/8", "9/8", "12/8"]); self.time_signature_box.setCurrentText("4/4"); self.time_signature_box.currentTextChanged.connect(self.set_time_signature)
        self.quantisation_box = QComboBox(); self.quantisation_box.addItems(["None", "1/4", "1/8", "1/16", "1/32"]); self.quantisation_box.currentTextChanged.connect(self.set_quantisation)
        self.count_in_box = QComboBox(); self.count_in_box.addItems(["0 bars", "1 bar", "2 bars"]); self.count_in_box.setCurrentText("1 bar")
        self.metronome_button = QPushButton("Metronome: OFF"); self.metronome_button.setCheckable(True); self.metronome_button.toggled.connect(self.toggle_metronome)
        self.marker_button = QPushButton("Add section marker"); self.marker_button.clicked.connect(self.add_section_marker)
        self.record_button = QPushButton("Start recording"); self.record_button.clicked.connect(self.toggle_recording)
        self.recording_time_label = QLabel("00:00"); self.recording_time_label.setMinimumWidth(58)
        self.rests_button = QPushButton("Auto rests: ON"); self.rests_button.setCheckable(True); self.rests_button.setChecked(True); self.rests_button.toggled.connect(self.set_auto_rests)
        self.key_box = QComboBox(); self.key_box.addItems(["C major","G major","D major","A major","E major","B major","F♯ major","C♯ major","F major","B♭ major","E♭ major","A♭ major","D♭ major","G♭ major","C♭ major"]); self.key_box.currentTextChanged.connect(self.set_key)
        self.save_button = QPushButton("Save sheet"); self.save_button.clicked.connect(self.save_sheet)
        self.new_button = QPushButton("New sheet"); self.new_button.clicked.connect(self.new_sheet)
        for w in (self.scan_button,self.device_box,self.connect_button,self.disconnect_button,self.pause_button,self.tempo_box,self.time_signature_box,self.quantisation_box,self.key_box,self.rests_button,self.save_button,self.new_button): controls.addWidget(w)
        ll.addLayout(controls)
        recording_controls = QHBoxLayout()
        recording_controls.addWidget(QLabel("Count-in")); recording_controls.addWidget(self.count_in_box)
        recording_controls.addWidget(self.record_button); recording_controls.addWidget(QLabel("Elapsed")); recording_controls.addWidget(self.recording_time_label)
        recording_controls.addWidget(self.metronome_button); recording_controls.addWidget(self.marker_button); recording_controls.addStretch(1)
        ll.addLayout(recording_controls)
        edit_controls = QHBoxLayout()
        edit_controls.addWidget(QLabel("Selected note · MIDI pitch"))
        self.edit_pitch_box = QSpinBox(); self.edit_pitch_box.setRange(21, 108); self.edit_pitch_box.setValue(60)
        edit_controls.addWidget(self.edit_pitch_box)
        edit_controls.addWidget(QLabel("Duration (ms)"))
        self.edit_duration_box = QSpinBox(); self.edit_duration_box.setRange(50, 10000); self.edit_duration_box.setValue(350)
        edit_controls.addWidget(self.edit_duration_box)
        mark_controls = QHBoxLayout()
        mark_controls.addWidget(QLabel("Articulation"))
        self.articulation_box = QComboBox(); self.articulation_box.addItems(["None", "Staccato", "Accent", "Tenuto", "Marcato"])
        mark_controls.addWidget(self.articulation_box)
        mark_controls.addWidget(QLabel("Dynamic"))
        self.dynamic_box = QComboBox(); self.dynamic_box.addItems(["Auto", "ppp", "pp", "p", "mp", "mf", "f", "ff", "fff"])
        mark_controls.addWidget(self.dynamic_box)
        mark_controls.addStretch(1)
        self.apply_edit_button = QPushButton("Apply note edit"); self.apply_edit_button.setEnabled(False); self.apply_edit_button.clicked.connect(self.apply_note_edit)
        self.delete_note_button = QPushButton("Delete selected note"); self.delete_note_button.setEnabled(False); self.delete_note_button.clicked.connect(self.delete_selected_note)
        edit_controls.addWidget(self.apply_edit_button); edit_controls.addWidget(self.delete_note_button)
        self.tie_button = QPushButton("Start tie"); self.tie_button.setEnabled(False); self.tie_button.clicked.connect(self.toggle_tie)
        self.remove_tie_button = QPushButton("Remove tie"); self.remove_tie_button.setEnabled(False); self.remove_tie_button.clicked.connect(self.remove_selected_tie)
        edit_controls.addWidget(self.tie_button); edit_controls.addWidget(self.remove_tie_button); edit_controls.addStretch(1)
        ll.addLayout(edit_controls)
        ll.addLayout(mark_controls)
        export_controls = QHBoxLayout()
        export_controls.addWidget(QLabel("Export"))
        for caption, handler in (("PDF", self.export_pdf), ("MusicXML", self.export_musicxml),
                                 ("MIDI", self.export_midi), ("PNG", self.export_png), ("SVG", self.export_svg)):
            export_button = QPushButton(caption)
            export_button.clicked.connect(handler)
            export_controls.addWidget(export_button)
        export_controls.addStretch(1)
        ll.addLayout(export_controls)
        self.piano_roll = PianoRollView()
        self.tabs.addTab(self.piano_roll, "Piano roll")
        self.chord_label = QLabel("Chord recognition: waiting for notes")
        self.chord_label.setObjectName("muted")
        ll.addWidget(self.chord_label)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True); self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.staff = StaffView(); self.staff.note_selected.connect(self.on_note_selected); self.scroll.setWidget(self.staff); ll.addWidget(self.scroll,1)
        self.latest = QLabel("Waiting for MIDI input"); self.latest.setAlignment(Qt.AlignmentFlag.AlignCenter); self.latest.setStyleSheet("font-size:20px;font-weight:600;padding:8px;"); ll.addWidget(self.latest)
        self.event_label = QLabel("Notes received: 0"); self.event_label.setObjectName("muted"); ll.addWidget(self.event_label)
        self.pedal_label = QLabel("Sustain pedal: released"); self.pedal_label.setObjectName("muted"); ll.addWidget(self.pedal_label)
        self.status_label = QLabel("Ready · Turn on Bluetooth, then scan for your RP107."); self.status_label.setObjectName("muted"); ll.addWidget(self.status_label)
        self.tabs.addTab(live,"Live transcription")
        library = QWidget(); bl = QVBoxLayout(library); bl.addWidget(QLabel("Saved sheet music"))
        self.library_list = QListWidget(); bl.addWidget(self.library_list,1)
        row = QHBoxLayout(); refresh = QPushButton("Refresh library"); refresh.clicked.connect(self.refresh_library); open_btn = QPushButton("Open selected"); open_btn.clicked.connect(self.open_selected); delete_btn = QPushButton("Delete selected"); delete_btn.clicked.connect(self.delete_selected)
        row.addWidget(refresh); row.addWidget(open_btn); row.addWidget(delete_btn); bl.addLayout(row); self.tabs.addTab(library,"Sheet library")
        takes = QWidget(); tl = QVBoxLayout(takes)
        tl.addWidget(QLabel("Recording takes · automatically saved while recording"))
        self.take_list = QListWidget(); tl.addWidget(self.take_list, 1)
        take_buttons = QHBoxLayout()
        for caption, handler in (("Refresh takes", self.refresh_takes), ("Open take", self.open_selected_take), ("Rename take", self.rename_selected_take), ("Delete take", self.delete_selected_take)):
            button = QPushButton(caption); button.clicked.connect(handler); take_buttons.addWidget(button)
        tl.addLayout(take_buttons); self.tabs.addTab(takes, "Recording takes")
        self.setCentralWidget(root); self.refresh_library(); self.refresh_takes()
        QTimer.singleShot(500, self.check_recovery)

    def export_data(self) -> dict:
        return {
            "notes": [dict(note) for note in self.staff.records],
            "pedals": [dict(item) for item in self.staff.pedals],
            "ties": [list(pair) for pair in self.staff.ties],
            "markers": [dict(item) for item in self.staff.markers],
            "tempo_bpm": self.tempo_bpm,
            "time_signature": self.time_signature,
            "key_signature": self.key_signature,
            "quantisation": self.quantisation,
            "auto_rests": self.auto_rests,
        }

    def export_musicxml(self) -> None:
        if not self.staff.records:
            self.set_status("Record or open notes before exporting."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export MusicXML", "NoteFlow-score.musicxml", "MusicXML (*.musicxml *.xml)")
        if not path: return
        try:
            Path(path).write_text(build_musicxml(self.export_data()), encoding="utf-8")
            self.set_status(f"MusicXML exported: {Path(path).name}")
        except Exception as exc: QMessageBox.critical(self, "MusicXML export failed", str(exc))

    def export_midi(self) -> None:
        if not self.staff.records:
            self.set_status("Record or open notes before exporting."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export MIDI", "NoteFlow-performance.mid", "MIDI files (*.mid *.midi)")
        if not path: return
        try:
            Path(path).write_bytes(build_midi(self.export_data()))
            self.set_status(f"MIDI exported: {Path(path).name}")
        except Exception as exc: QMessageBox.critical(self, "MIDI export failed", str(exc))

    def export_png(self) -> None:
        if not self.staff.records:
            self.set_status("Record or open notes before exporting."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export score image", "NoteFlow-score.png", "PNG image (*.png)")
        if not path: return
        try:
            image = QImage(self.staff.size(), QImage.Format.Format_ARGB32)
            image.fill(QColor("#080808"))
            painter = QPainter(image); self.staff.render(painter); painter.end()
            if not image.save(path, "PNG"): raise RuntimeError("Qt could not write the PNG image.")
            self.set_status(f"PNG exported: {Path(path).name}")
        except Exception as exc: QMessageBox.critical(self, "PNG export failed", str(exc))

    def export_svg(self) -> None:
        if not self.staff.records:
            self.set_status("Record or open notes before exporting."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export vector score", "NoteFlow-score.svg", "SVG image (*.svg)")
        if not path: return
        try:
            generator = QSvgGenerator(); generator.setFileName(path)
            generator.setSize(self.staff.size()); generator.setViewBox(self.staff.rect())
            painter = QPainter(generator); self.staff.render(painter); painter.end()
            self.set_status(f"SVG exported: {Path(path).name}")
        except Exception as exc: QMessageBox.critical(self, "SVG export failed", str(exc))

    def export_pdf(self) -> None:
        if not self.staff.records:
            self.set_status("Record or open notes before exporting."); return
        path, _ = QFileDialog.getSaveFileName(self, "Export printable score", "NoteFlow-score.pdf", "PDF document (*.pdf)")
        if not path: return
        try:
            writer = QPdfWriter(path); writer.setResolution(120)
            writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            painter = QPainter(writer)
            scale = writer.width() / max(1, self.staff.width())
            source_page_height = max(1, int(writer.height() / scale))
            total_height = max(self.staff.height(), self.staff.minimumHeight())
            page_top = 0
            while page_top < total_height:
                painter.save(); painter.scale(scale, scale); painter.translate(0, -page_top)
                self.staff.render(painter); painter.restore()
                page_top += source_page_height
                if page_top < total_height: writer.newPage()
            painter.end()
            self.set_status(f"PDF exported: {Path(path).name}")
        except Exception as exc: QMessageBox.critical(self, "PDF export failed", str(exc))

    def refresh_intelligence_views(self) -> None:
        self.piano_roll.set_records(self.staff.records, self.staff.origin_ms)
        recognised = chord_events(self.staff.records)
        if recognised and self.staff.records:
            latest = recognised[-1]
            newest_start = max(int(note.get("start", 0)) for note in self.staff.records)
            if newest_start - latest["start"] <= 75:
                symbol, name = dynamic_from_velocity(latest["velocity"])
                self.chord_label.setText(f"Recognised chord: {latest['label']} · {latest['notes']} notes · average dynamic {symbol} ({name})")
                return
        self.chord_label.setText("Chord recognition: no chord in the latest note group")

    def connect_device(self) -> None:
        if self.device_box.currentData(): self.worker.send("connect",self.device_box.currentData())
    def show_devices(self, devices) -> None:
        self.device_box.clear()
        for name,address in devices: self.device_box.addItem(f"{name} · {address}",address)
        if not devices: self.set_status("No matching device found. Wake the piano and scan again.")
    def show_note(self, event: MidiEvent) -> None:
        self.last_event_timestamp_ms = int(event.timestamp_ms)
        if not self.recording_active or self.count_in_remaining > 0:
            if event.kind in ("sustain_on", "sustain_off"):
                self.pedal_label.setText("Sustain pedal: pressed" if event.kind == "sustain_on" else "Sustain pedal: released")
            return
        if event.kind == "sustain_on": self.pedal_label.setText("Sustain pedal: pressed")
        elif event.kind == "sustain_off": self.pedal_label.setText("Sustain pedal: released")
        elif event.kind == "note_on":
            if self.paused: return
            self.count += 1
            dynamic_symbol, dynamic_name = dynamic_from_velocity(event.velocity)
            self.latest.setText(f"{note_name(event.note)} · velocity {event.velocity} · {dynamic_symbol} ({dynamic_name})")
            self.event_label.setText(f"Notes received: {self.count}")
            self.staff.add_event(event)
        elif event.kind == "note_off" and not self.paused: self.staff.add_event(event)
        elif event.kind in ("sustain_on","sustain_off") and not self.paused: self.staff.add_event(event)
        self.refresh_intelligence_views()
        self.autosave_current_take()
        current_system = self.staff.system_index(event.timestamp_ms) if event.kind == "note_on" else self.staff.system_index(self.last_event_timestamp_ms or 0)
        if current_system > self.staff.last_auto_scroll_system:
            self.staff.last_auto_scroll_system = current_system
            target = max(0, (current_system - 2) * self.staff.SYSTEM_HEIGHT)
            self.scroll.verticalScrollBar().setValue(target)
    def toggle_recording(self) -> None:
        if self.recording_active or self.count_in_remaining > 0:
            self.count_in_timer.stop()
            self.metronome_timer.stop()
            self.elapsed_timer.stop()
            if self.recording_started_at is not None:
                self.take_elapsed_ms = int((time.monotonic() - self.recording_started_at) * 1000)
            self.recording_active = False
            self.count_in_remaining = 0
            self.recording_started_at = None
            self.record_button.setText("Start recording")
            self.autosave_timer.stop(); self.autosave_current_take(final=True)
            self.set_status("Recording stopped and take saved automatically.")
            return
        bars = int(self.count_in_box.currentText().split()[0])
        numerator, denominator = (int(part) for part in self.time_signature.split("/"))
        beats_per_bar = numerator * 4 / denominator
        self.count_in_remaining = int(beats_per_bar * bars)
        if self.count_in_remaining:
            beat_ms = max(100, int(60000 / self.tempo_bpm))
            self.record_button.setText(f"Count-in: {self.count_in_remaining}")
            self.set_status(f"Count-in: {bars} bar(s). Play when recording begins.")
            QApplication.beep()
            self.count_in_timer.start(beat_ms)
        else:
            self.begin_recording()

    def count_in_tick(self) -> None:
        self.count_in_remaining -= 1
        if self.count_in_remaining > 0:
            self.record_button.setText(f"Count-in: {self.count_in_remaining}")
            QApplication.beep()
        else:
            self.count_in_timer.stop()
            self.begin_recording()

    def begin_recording(self) -> None:
        self.staff.clear(); self.refresh_intelligence_views(); self.count = 0
        self.event_label.setText("Notes received: 0"); self.latest.setText("Waiting for MIDI input"); self.pending.clear()
        self.current_take_id = uuid.uuid4().hex
        self.current_take_title = f"Take {datetime.now().strftime('%Y-%m-%d %H-%M-%S')}"
        self.take_started_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        self.take_elapsed_ms = 0; self.last_event_timestamp_ms = None
        self.recovery_path.unlink(missing_ok=True)
        self.recording_active = True
        self.recording_started_at = time.monotonic()
        self.autosave_timer.start(); self.autosave_current_take()
        self.record_button.setText("Stop recording")
        self.recording_time_label.setText("00:00")
        self.elapsed_timer.start()
        if self.metronome_button.isChecked():
            self.start_metronome()
        self.set_status("Recording — play your piano.")

    def toggle_metronome(self, enabled: bool) -> None:
        self.metronome_button.setText("Metronome: ON" if enabled else "Metronome: OFF")
        if enabled and self.recording_active:
            self.start_metronome()
        else:
            self.metronome_timer.stop()

    def start_metronome(self) -> None:
        beat_ms = max(100, int(60000 / self.tempo_bpm))
        self.metronome_timer.start(beat_ms)
        QApplication.beep()

    def metronome_tick(self) -> None:
        if self.recording_active and not self.paused:
            QApplication.beep()

    def update_recording_time(self) -> None:
        if self.recording_started_at is None:
            return
        self.take_elapsed_ms = int((time.monotonic() - self.recording_started_at) * 1000)
        seconds = self.take_elapsed_ms // 1000
        self.recording_time_label.setText(f"{seconds // 60:02d}:{seconds % 60:02d}")

    def on_note_selected(self, index: int, note: dict) -> None:
        self.refresh_intelligence_views()
        enabled = index >= 0 and bool(note)
        self.apply_edit_button.setEnabled(enabled)
        self.delete_note_button.setEnabled(enabled)
        self.tie_button.setEnabled(enabled or self.staff.pending_tie_start is not None)
        self.remove_tie_button.setEnabled(enabled and any(index in pair for pair in self.staff.ties for index in [self.staff.selected_index]))
        if self.staff.pending_tie_start is not None:
            self.tie_button.setText("Finish tie")
        else:
            self.tie_button.setText("Start tie")
        if enabled:
            self.edit_pitch_box.setValue(int(note.get("pitch", 60)))
            self.edit_duration_box.setValue(int(note.get("duration", 350)))
            self.articulation_box.setCurrentText(str(note.get("articulation", "None")))
            self.dynamic_box.setCurrentText(str(note.get("dynamic", "Auto")))
        else:
            self.edit_pitch_box.setValue(60)
            self.edit_duration_box.setValue(350)
            self.articulation_box.setCurrentText("None")
            self.dynamic_box.setCurrentText("Auto")

    def apply_note_edit(self) -> None:
        self.staff.update_selected_note(self.edit_pitch_box.value(), self.edit_duration_box.value(),
                                        self.articulation_box.currentText(), self.dynamic_box.currentText())
        self.autosave_current_take(); self.set_status("Selected note updated.")

    def delete_selected_note(self) -> None:
        self.staff.delete_selected_note()
        self.autosave_current_take(); self.set_status("Selected note deleted.")

    def toggle_tie(self) -> None:
        if self.staff.pending_tie_start is None:
            if self.staff.start_tie():
                self.tie_button.setText("Finish tie")
                self.set_status("First note selected for tie. Now select the next note.")
            return
        success, message = self.staff.finish_tie()
        if success:
            self.tie_button.setText("Start tie")
            self.set_status(message)
        else:
            self.set_status(message)
        self.on_note_selected(self.staff.selected_index if self.staff.selected_index is not None else -1,
                              dict(self.staff.records[self.staff.selected_index]) if self.staff.selected_index is not None else {})

    def remove_selected_tie(self) -> None:
        if self.staff.remove_tie_for_selected_note():
            self.set_status("Tie removed.")
        else:
            self.set_status("The selected note has no tie to remove.")
        self.on_note_selected(self.staff.selected_index if self.staff.selected_index is not None else -1,
                              dict(self.staff.records[self.staff.selected_index]) if self.staff.selected_index is not None else {})

    def set_tempo(self, value: int) -> None:
        self.tempo_bpm = value; self.staff.tempo_bpm = value; self.staff.update()
        if self.recording_active and self.metronome_timer.isActive(): self.metronome_timer.start(max(100, int(60000 / value)))
        if self.count_in_timer.isActive(): self.count_in_timer.start(max(100, int(60000 / value)))
    def set_time_signature(self, value: str) -> None:
        self.time_signature = value; self.staff.time_signature = value; self.staff.update()
    def set_quantisation(self, value: str) -> None:
        self.quantisation = value; self.staff.quantisation = value; self.staff.update()
    def set_key(self, value: str) -> None:
        self.key_signature = value; self.staff.key_signature = value; self.staff.update()
    def set_auto_rests(self, enabled: bool) -> None:
        self.auto_rests = enabled; self.staff.auto_rests = enabled
        self.rests_button.setText("Auto rests: ON" if enabled else "Auto rests: OFF")
        self.staff.update()
    def toggle_pause(self) -> None:
        self.paused = not self.paused; self.pause_button.setText("Resume writing" if self.paused else "Pause writing"); self.set_status("Writing paused — MIDI remains connected." if self.paused else "Writing resumed.")
    def set_status(self,message:str) -> None: self.status_label.setText(message)
    def show_error(self,message:str) -> None: self.set_status(f"Error: {message}")
    def new_sheet(self) -> None:
        if self.recording_active or self.count_in_remaining: self.toggle_recording()
        if self.staff.records or self.staff.pedals:
            answer = QMessageBox.question(self,"New sheet","Start a new sheet? Save the current one first if you want to keep it.")
            if answer != QMessageBox.StandardButton.Yes: return
        self.staff.clear(); self.current_take_id = None; self.current_take_title = "Untitled take"; self.refresh_intelligence_views(); self.count=0; self.event_label.setText("Notes received: 0"); self.latest.setText("Waiting for MIDI input")
    def add_section_marker(self) -> None:
        if not self.staff.records:
            self.set_status("Record some notes before adding a section marker."); return
        labels = ["Intro", "Verse", "Pre-Chorus", "Chorus", "Bridge", "Outro", "Custom..."]
        label, ok = QInputDialog.getItem(self, "Section marker", "Choose a section:", labels, 0, False)
        if not ok: return
        if label == "Custom...":
            label, ok = QInputDialog.getText(self, "Custom marker", "Section name:")
            if not ok or not label.strip(): return
        marker_time = self.last_event_timestamp_ms or max(int(n.get("start", 0)) for n in self.staff.records)
        self.staff.markers.append({"time": int(marker_time), "label": label.strip()})
        self.staff.update(); self.autosave_current_take(); self.set_status(f"Added {label.strip()} marker.")

    def take_payload(self) -> dict:
        if self.recording_active and self.recording_started_at is not None:
            self.take_elapsed_ms = int((time.monotonic() - self.recording_started_at) * 1000)
        return {"id": self.current_take_id, "title": self.current_take_title,
                "created_at": self.take_started_iso or datetime.now().astimezone().isoformat(timespec="seconds"),
                "duration_ms": int(self.take_elapsed_ms), "notes": self.staff.records,
                "pedals": self.staff.pedals, "ties": self.staff.ties, "markers": self.staff.markers,
                "tempo_bpm": self.tempo_bpm, "key_signature": self.key_signature,
                "auto_rests": self.auto_rests, "time_signature": self.time_signature,
                "quantisation": self.quantisation}

    def autosave_current_take(self, final: bool = False) -> None:
        if not self.current_take_id: return
        try:
            payload = self.take_payload()
            write_json_atomic(takes_dir() / f"{self.current_take_id}.json", payload)
            write_json_atomic(self.recovery_path, payload)
            if final: self.refresh_takes()
        except Exception as exc:
            self.set_status(f"Auto-save error: {exc}")

    def refresh_takes(self) -> None:
        if not hasattr(self, "take_list"): return
        self.take_list.clear()
        files = [p for p in takes_dir().glob("*.json") if p.name != "_recovery.json"]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                created = data.get("created_at", "Unknown date")
                seconds = max(0, int(data.get("duration_ms", 0))) // 1000
                item = QListWidgetItem(f"{data.get('title', path.stem)} · {created} · {seconds // 60:02d}:{seconds % 60:02d} · {len(data.get('notes', []))} notes")
                item.setData(Qt.ItemDataRole.UserRole, path.name); self.take_list.addItem(item)
            except Exception: continue

    def selected_take_path(self) -> Path | None:
        item = self.take_list.currentItem()
        return takes_dir() / item.data(Qt.ItemDataRole.UserRole) if item else None

    def load_take_data(self, data: dict) -> None:
        self.staff.load_data(data); self.refresh_intelligence_views()
        self.tempo_bpm = int(data.get("tempo_bpm", 120)); self.time_signature = data.get("time_signature", "4/4")
        self.quantisation = data.get("quantisation", "None"); self.key_signature = data.get("key_signature", "C major")
        self.tempo_box.setValue(self.tempo_bpm); self.time_signature_box.setCurrentText(self.time_signature)
        self.quantisation_box.setCurrentText(self.quantisation); self.key_box.setCurrentText(self.key_signature)
        self.staff.tempo_bpm = self.tempo_bpm; self.staff.time_signature = self.time_signature
        self.staff.quantisation = self.quantisation; self.staff.key_signature = self.key_signature
        self.auto_rests = bool(data.get("auto_rests", True)); self.staff.auto_rests = self.auto_rests
        self.rests_button.setChecked(self.auto_rests); self.count = len(data.get("notes", []))
        self.event_label.setText(f"Notes in take: {self.count}")
        duration = int(data.get("duration_ms", 0)); self.recording_time_label.setText(f"{duration // 60000:02d}:{(duration // 1000) % 60:02d}")
        self.refresh_intelligence_views(); self.staff.update()

    def open_selected_take(self) -> None:
        path = self.selected_take_path()
        if self.recording_active or self.count_in_remaining: self.toggle_recording()
        if not path: return
        try:
            data = json.loads(path.read_text(encoding="utf-8")); self.load_take_data(data)
            self.current_take_id = data.get("id", path.stem); self.current_take_title = data.get("title", path.stem)
            self.take_started_iso = data.get("created_at"); self.take_elapsed_ms = int(data.get("duration_ms", 0))
            self.tabs.setCurrentIndex(0); self.set_status(f"Opened take '{self.current_take_title}'.")
        except Exception as exc: QMessageBox.critical(self, "Could not open take", str(exc))

    def rename_selected_take(self) -> None:
        path = self.selected_take_path()
        if not path: return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            name, ok = QInputDialog.getText(self, "Rename take", "New take name:", text=data.get("title", "Untitled take"))
            if not ok or not name.strip(): return
            data["title"] = name.strip(); write_json_atomic(path, data)
            if data.get("id") == self.current_take_id: self.current_take_title = name.strip()
            self.refresh_takes(); self.set_status(f"Renamed take to '{name.strip()}'.")
        except Exception as exc: QMessageBox.critical(self, "Could not rename take", str(exc))

    def delete_selected_take(self) -> None:
        path = self.selected_take_path()
        if not path: return
        if self.recording_active and path.stem == self.current_take_id:
            self.set_status("Stop recording before deleting the active take."); return
        if QMessageBox.question(self, "Delete take", f"Delete '{path.stem}'? This cannot be undone.") != QMessageBox.StandardButton.Yes: return
        path.unlink(missing_ok=True)
        if path.stem == self.current_take_id: self.current_take_id = None
        self.refresh_takes(); self.set_status("Take deleted.")

    def check_recovery(self) -> None:
        if not self.recovery_path.exists(): return
        try:
            data = json.loads(self.recovery_path.read_text(encoding="utf-8"))
            if not data.get("notes") and not data.get("pedals"): return
            answer = QMessageBox.question(self, "Recover recording", f"A recoverable take '{data.get('title', 'Untitled take')}' was found. Restore it?")
            if answer == QMessageBox.StandardButton.Yes:
                self.load_take_data(data); self.current_take_id = data.get("id") or uuid.uuid4().hex
                self.current_take_title = data.get("title", "Recovered take"); self.take_started_iso = data.get("created_at")
                self.take_elapsed_ms = int(data.get("duration_ms", 0))
                write_json_atomic(takes_dir() / f"{self.current_take_id}.json", self.take_payload())
                self.refresh_takes(); self.set_status("Recovered your previous recording.")
            else: self.recovery_path.unlink(missing_ok=True)
        except Exception as exc: self.set_status(f"Recovery check failed: {exc}")

    def save_sheet(self) -> None:
        if not self.staff.records and not self.staff.pedals:
            QMessageBox.information(self,"Nothing to save","Play something first, then save the sheet."); return
        name,ok = QInputDialog.getText(self,"Save sheet","Name this recording:")
        if not ok or not name.strip(): return
        safe = "".join(c for c in name.strip() if c.isalnum() or c in " -_").strip() or "Untitled"
        data={"title":safe,"notes":self.staff.records,"pedals":self.staff.pedals,"ties":self.staff.ties,"markers":self.staff.markers,"tempo_bpm":self.tempo_bpm,"key_signature":self.key_signature,"auto_rests":self.auto_rests,"time_signature":self.time_signature,"quantisation":self.quantisation}
        path=library_dir()/(safe+".json")
        if path.exists():
            answer=QMessageBox.question(self,"Replace sheet",f"{safe} already exists. Replace it?")
            if answer != QMessageBox.StandardButton.Yes: return
        path.write_text(json.dumps(data,indent=2),encoding="utf-8"); self.refresh_library(); self.set_status(f"Saved '{safe}' to your sheet library.")
    def refresh_library(self) -> None:
        self.library_list.clear()
        for path in sorted(library_dir().glob("*.json"),key=lambda p:p.stat().st_mtime,reverse=True): self.library_list.addItem(path.stem)
    def open_selected(self) -> None:
        item=self.library_list.currentItem()
        if not item: return
        path=library_dir()/(item.text()+".json")
        try:
            data=json.loads(path.read_text(encoding="utf-8")); self.current_take_id = None; self.staff.load_data(data); self.refresh_intelligence_views(); self.tempo_bpm=int(data.get("tempo_bpm",120)); self.time_signature=data.get("time_signature","4/4"); self.quantisation=data.get("quantisation","None"); self.key_signature=data.get("key_signature","C major"); self.tempo_box.setValue(self.tempo_bpm); self.time_signature_box.setCurrentText(self.time_signature); self.quantisation_box.setCurrentText(self.quantisation); self.key_box.setCurrentText(self.key_signature); self.staff.tempo_bpm=self.tempo_bpm; self.staff.time_signature=self.time_signature; self.staff.quantisation=self.quantisation; self.staff.key_signature=self.key_signature; self.auto_rests=bool(data.get("auto_rests",True)); self.staff.auto_rests=self.auto_rests; self.rests_button.setChecked(self.auto_rests); self.count=len(data.get("notes",[])); self.event_label.setText(f"Notes in sheet: {self.count}"); self.tabs.setCurrentIndex(0); self.scroll.verticalScrollBar().setValue(0); self.set_status(f"Opened '{data.get('title',item.text())}'.")
        except Exception as exc: QMessageBox.critical(self,"Could not open sheet",str(exc))
    def delete_selected(self) -> None:
        item=self.library_list.currentItem()
        if not item: return
        path=library_dir()/(item.text()+".json")
        if QMessageBox.question(self,"Delete sheet",f"Delete '{item.text()}'?") == QMessageBox.StandardButton.Yes: path.unlink(missing_ok=True); self.refresh_library()
    def closeEvent(self,event) -> None:
        self.count_in_timer.stop(); self.metronome_timer.stop(); self.elapsed_timer.stop(); self.autosave_timer.stop()
        self.autosave_current_take(final=True)
        self.recovery_path.unlink(missing_ok=True)
        self.worker.send("stop"); self.worker.wait(2500); super().closeEvent(event)

def main() -> None:
    app=QApplication([]); window=MainWindow(); window.show(); app.exec()

if __name__ == "__main__": main()
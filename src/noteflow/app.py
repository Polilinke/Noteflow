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
from PySide6.QtGui import QFont, QPainter, QPen, QBrush, QAction, QPainterPath
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow, QPushButton,
    QVBoxLayout, QWidget, QScrollArea, QTabWidget, QListWidget, QFileDialog,
    QMessageBox, QInputDialog, QSpinBox, QListWidgetItem,
)

from noteflow.ble_midi import BleMidiConnection, MidiEvent
from noteflow.notation import note_name, note_spelling, staff_position
from noteflow.musical_intelligence import chord_events, dynamic_from_velocity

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
            # Brighter/stronger bars represent higher MIDI velocity; labels remain textual.
            shade = 55 + int(velocity * 1.5)
            p.setPen(QPen(Qt.GlobalColor.cyan, 1))
            p.setBrush(QBrush(Qt.GlobalColor.cyan))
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
        self.setMinimumHeight(410)
        self.setMinimumWidth(1500)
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
        self.setMinimumWidth(1500); self.update()

    def load_data(self, data: dict) -> None:
        self.records = list(data.get("notes", []))
        self.pedals = list(data.get("pedals", []))
        self.markers = list(data.get("markers", []))
        self.ties = [list(pair) for pair in data.get("ties", []) if isinstance(pair, (list, tuple)) and len(pair) == 2]
        self.pending_tie_start = None
        self.tempo_bpm = int(data.get("tempo_bpm", 120))
        self.time_signature = data.get("time_signature", "4/4")
        self.quantisation = data.get("quantisation", "None")
        self.key_signature = data.get("key_signature", "C major")
        times = [n.get("start", 0) for n in self.records] + [p.get("time", 0) for p in self.pedals]
        self.origin_ms = min(times) if times else None
        self._resize_for_content(); self.update()

    PAGE_WIDTH = 1100
    PAGE_MARGIN = 70

    def _resize_for_content(self) -> None:
        last = max([n.get("start", 0) + n.get("duration", 350) for n in self.records] + [p.get("time", 0) for p in self.pedals] + [0])
        content_width = 145 + last / 1000 * self.pixels_per_second + 100
        page_count = max(1, int((content_width - self.PAGE_MARGIN) // (self.PAGE_WIDTH - self.PAGE_MARGIN)) + 1)
        self.setMinimumWidth(page_count * self.PAGE_WIDTH)

    def add_event(self, event: MidiEvent) -> None:
        if event.kind == "sustain_on":
            self.pedals.append({"time": event.timestamp_ms, "down": True})
        elif event.kind == "sustain_off":
            self.pedals.append({"time": event.timestamp_ms, "down": False})
        elif event.kind == "note_on":
            self.records.append({"pitch": event.note, "velocity": event.velocity, "start": event.timestamp_ms, "duration": 350, "end": None})
        elif event.kind == "note_off":
            for note in reversed(self.records):
                if note["pitch"] == event.note and note.get("end") is None:
                    note["end"] = event.timestamp_ms
                    note["duration"] = max(90, event.timestamp_ms - note["start"])
                    break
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
        x = 145 + int((start - origin) / 1000 * self.pixels_per_second)
        clef, staff_step = staff_position(int(note["pitch"]))
        top = 70 if clef == "treble" else 220
        return x, int(top + 48 - staff_step * 6)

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

    def update_selected_note(self, pitch: int, duration: int) -> None:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.records):
            return
        self.records[self.selected_index]["pitch"] = max(21, min(108, pitch))
        self.records[self.selected_index]["duration"] = max(50, duration)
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

    def remove_tie_for_selected_note(self) -> bool:
        if self.selected_index is None:
            return False
        before = len(self.ties)
        self.ties = [pair for pair in self.ties if self.selected_index not in pair]
        if self.pending_tie_start == self.selected_index:
            self.pending_tie_start = None
        changed = len(self.ties) != before
        if changed:
            self.update()
        return changed

    def _prune_invalid_ties(self) -> None:
        self.ties = [
            [first, second] for first, second in self.ties
            if 0 <= first < len(self.records)
            and 0 <= second < len(self.records)
            and int(self.records[first]["pitch"]) == int(self.records[second]["pitch"])
            and int(self.records[second]["start"]) > int(self.records[first]["start"])
        ]

    def paintEvent(self, _event) -> None:
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), Qt.GlobalColor.black)
        white = QPen(Qt.GlobalColor.white, 1.35)
        p.setPen(white); p.setFont(QFont("Segoe UI", 10))
        left, treble_top, bass_top, gap = 95, 70, 220, 12
        # Each fixed-width region is a separate landscape score page in the horizontal workspace.
        page_count = max(1, (self.width() + self.PAGE_WIDTH - 1) // self.PAGE_WIDTH)
        for page in range(page_count):
            page_left = page * self.PAGE_WIDTH
            page_right = page_left + self.PAGE_WIDTH
            if page:
                p.setPen(QPen(Qt.GlobalColor.darkGray, 1.2))
                p.drawLine(page_left, 12, page_left, 395)
            p.setPen(white)
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(page_left + 22, 24, f"NOTEFLOW  /  PAGE {page + 1}  /  {self.time_signature}")
            p.setPen(white)
            for top in (treble_top, bass_top):
                for i in range(5):
                    y = top + i * gap
                    p.drawLine(page_left + left, y, page_right - 35, y)
        p.setFont(QFont("Segoe UI Symbol", 34))
        p.drawText(28, treble_top + 42, "𝄞"); p.drawText(28, bass_top + 42, "𝄢")
        p.setFont(QFont("Segoe UI", 9)); p.drawText(26, 355, "PED.")
        # Tempo is quarter-notes per minute; convert the time signature to quarter-note beats per bar.
        beat_ms = 60000 / max(1, self.tempo_bpm)
        numerator, denominator = (int(part) for part in self.time_signature.split("/"))
        beats_per_bar = numerator * 4 / denominator
        measure_px = beat_ms * beats_per_bar / 1000 * self.pixels_per_second
        p.setPen(QPen(Qt.GlobalColor.white, 0.8))
        x = 145
        while x < self.width():
            # Keep barlines continuous across pages; page boundaries remain visually distinct.
            p.drawLine(int(x), treble_top, int(x), bass_top + 48)
            x += max(1, measure_px)
        # Subtle page edges and bottom labels make the page count explicit while scrolling.
        p.setPen(QPen(Qt.GlobalColor.darkGray, 1, Qt.PenStyle.DashLine))
        for page in range(1, page_count):
            edge = page * self.PAGE_WIDTH
            p.drawLine(edge, 12, edge, 395)
        p.setPen(QPen(Qt.GlobalColor.gray, 1))
        p.setFont(QFont("Segoe UI", 8))
        for page in range(page_count):
            p.drawText(page * self.PAGE_WIDTH + 22, 402, f"PAGE {page + 1}")
        key_order = {"C major": ("", 0), "G major": ("♯", 1), "D major": ("♯", 2), "A major": ("♯", 3), "E major": ("♯", 4), "B major": ("♯", 5), "F♯ major": ("♯", 6), "C♯ major": ("♯", 7), "F major": ("♭", 1), "B♭ major": ("♭", 2), "E♭ major": ("♭", 3), "A♭ major": ("♭", 4), "D♭ major": ("♭", 5), "G♭ major": ("♭", 6), "C♭ major": ("♭", 7)}
        accidental, key_count = key_order.get(self.key_signature, ("", 0))
        if key_count:
            p.setFont(QFont("Segoe UI Symbol", 14)); p.setPen(white)
            positions = [3, 0, 4, 1, 5, 2, 6] if accidental == "♯" else [6, 2, 5, 1, 4, 0, 3]
            for i in range(key_count):
                p.drawText(115 + i * 13, int(treble_top + 53 - positions[i] * (gap / 2)), accidental)
        # Notes at time-proportional horizontal positions; simultaneous notes share x.
        origin = self.origin_ms or 0
        grouped: dict[int, list[dict]] = defaultdict(list)
        quantise_step = {"None": 0, "1/4": beat_ms, "1/8": beat_ms / 2, "1/16": beat_ms / 4, "1/32": beat_ms / 8}[self.quantisation]
        def snapped(value: int) -> int:
            return origin + int(round((value - origin) / quantise_step) * quantise_step) if quantise_step else value
        for note_index, note in enumerate(self.records):
            display_start = snapped(int(note["start"]))
            x = 145 + int((display_start - origin) / 1000 * self.pixels_per_second)
            grouped[x].append({**note, "_note_index": note_index, "_display_duration": max(1, snapped(int(note.get("start", 0) + note.get("duration", 350))) - display_start) if quantise_step else int(note.get("duration", 350))})
        # Build notehead entries first so simultaneous notes can share a stem and
        # neighbouring short notes can be beamed together by beat and staff.
        entries = []
        for x, chord in grouped.items():
            for note in chord:
                clef, step = staff_position(int(note["pitch"]))
                base = treble_top + 48 if clef == "treble" else bass_top + 48
                y = int(base - step * (gap / 2))
                entries.append({**note, "_x": x, "_y": y, "_clef": clef, "_step": step})
        chord_groups: dict[tuple[int, str], list[dict]] = defaultdict(list)
        for note in entries:
            chord_groups[(note["_x"], note["_clef"])].append(note)

        beam_groups: dict[tuple[int, str, bool], list[dict]] = defaultdict(list)
        stem_info = {}
        for (x, clef), chord in chord_groups.items():
            # A chord receives one stem, placed according to its average staff position.
            average_step = sum(n["_step"] for n in chord) / len(chord)
            stem_up = average_step <= 2
            y_values = [n["_y"] for n in chord]
            stem_note = min(chord, key=lambda n: n["_y"]) if stem_up else max(chord, key=lambda n: n["_y"])
            stem_y = stem_note["_y"] - 3 if stem_up else stem_note["_y"] + 3
            stem_x = x + (6 if stem_up else -6)
            for note in chord:
                y = note["_y"]
                if y < (treble_top if clef == "treble" else bass_top) or y > (treble_top + 48 if clef == "treble" else bass_top + 48):
                    ledger_y = (treble_top + 48 if clef == "treble" else bass_top + 48) - round(note["_step"] / 2) * gap
                    p.setPen(white); p.drawLine(x - 11, ledger_y, x + 11, ledger_y)
                _letter, accidental, _octave = note_spelling(int(note["pitch"]))
                if accidental:
                    p.setPen(QPen(Qt.GlobalColor.white, 1.2)); p.setFont(QFont("Segoe UI Symbol", 13))
                    p.drawText(x - 20, y + 5, accidental)
                is_selected = int(note.get("_note_index", -1)) == self.selected_index
                note_color = Qt.GlobalColor.cyan if is_selected else Qt.GlobalColor.white
                p.setPen(QPen(note_color, 2 if is_selected else 1)); p.setBrush(QBrush(note_color))
                p.save(); p.translate(x, y); p.rotate(-18); p.drawEllipse(-8, -5, 16, 10); p.restore()
            # Use duration and beat position to identify eighth/sixteenth-note groups.
            longest_duration = max(int(n.get("_display_duration", n.get("duration", 350))) for n in chord)
            beat_index = int(round((x - 145) / max(1, beat_ms / 1000 * self.pixels_per_second)))
            beamable = beat_ms * 0.20 <= longest_duration <= beat_ms * 0.78
            if beamable:
                beam_groups[(beat_index, clef, stem_up)].append({
                    "x": x, "y": stem_y, "stem_x": stem_x, "stem_up": stem_up,
                    "duration": longest_duration, "chord": chord,
                })
            else:
                end_y = stem_y + (-31 if stem_up else 31)
                p.setPen(QPen(Qt.GlobalColor.white, 1.4)); p.drawLine(stem_x, stem_y, stem_x, end_y)
                if longest_duration < beat_ms * 0.48:
                    p.drawLine(stem_x, end_y, stem_x + (10 if stem_up else -10), end_y + (7 if stem_up else -7))
                elif longest_duration >= beat_ms * 3.5:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    for note in chord:
                        p.drawEllipse(note["_x"] - 7, note["_y"] - 4, 14, 8)

        # Draw connected beams for adjacent eighth/sixteenth notes in the same beat.
        beamed_note_ids = set()
        for _group_key, beam_notes in beam_groups.items():
            beam_notes.sort(key=lambda item: item["x"])
            if len(beam_notes) < 2:
                continue
            first, last = beam_notes[0], beam_notes[-1]
            if last["x"] - first["x"] > self.PAGE_WIDTH - 180:
                continue
            stem_up = first["stem_up"]
            direction = -1 if stem_up else 1
            beam_y = min(n["y"] for n in beam_notes) - 31 if stem_up else max(n["y"] for n in beam_notes) + 31
            for item in beam_notes:
                p.setPen(QPen(Qt.GlobalColor.white, 1.4))
                p.drawLine(item["stem_x"], item["y"], item["stem_x"], beam_y)
                for note in item["chord"]:
                    beamed_note_ids.add(note["_note_index"])
            # A thick sloped stroke is the primary beam.
            p.setPen(QPen(Qt.GlobalColor.white, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawLine(first["stem_x"], beam_y, last["stem_x"], beam_y + direction * 5)
            # A second beam marks sixteenth-note groups when every member is short enough.
            if all(item["duration"] <= beat_ms * 0.40 for item in beam_notes):
                secondary_y = beam_y + direction * 7
                p.setPen(QPen(Qt.GlobalColor.white, 1.4))
                p.drawLine(first["stem_x"], secondary_y, last["stem_x"], secondary_y)

        # Single short notes retain flags when no neighbouring note can form a beam.
        for _group_key, beam_notes in beam_groups.items():
            if len(beam_notes) != 1:
                continue
            item = beam_notes[0]
            end_y = item["y"] + (-31 if item["stem_up"] else 31)
            p.setPen(QPen(Qt.GlobalColor.white, 1.4))
            p.drawLine(item["stem_x"], item["y"], item["stem_x"], end_y)
            p.drawLine(item["stem_x"], end_y, item["stem_x"] + (10 if item["stem_up"] else -10), end_y + (7 if item["stem_up"] else -7))
        # Draw explicit ties above/below the noteheads. Ties are stored as note-index pairs.
        for first_index, second_index in self.ties:
            if not (0 <= first_index < len(self.records) and 0 <= second_index < len(self.records)):
                continue
            first_note = self.records[first_index]
            second_note = self.records[second_index]
            x1, y1 = self._note_screen_position(first_note)
            x2, y2 = self._note_screen_position(second_note)
            if x2 <= x1:
                continue
            # Place the tie opposite the stem direction, clear of noteheads.
            _clef, staff_step = staff_position(int(first_note["pitch"]))
            stem_up = staff_step <= 2
            arc_offset = 25 if stem_up else -25
            endpoint_offset = 2 if stem_up else -2
            path = QPainterPath()
            path.moveTo(x1 + 7, y1 + endpoint_offset)
            path.cubicTo(x1 + (x2 - x1) * 0.28, y1 + arc_offset,
                         x1 + (x2 - x1) * 0.72, y2 + arc_offset,
                         x2 - 7, y2 + endpoint_offset)
            tie_color = Qt.GlobalColor.cyan if self.selected_index in (first_index, second_index) else Qt.GlobalColor.white
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(tie_color, 1.8))
            p.drawPath(path)

        # Infer rests from gaps after merging overlapping note activity.
        intervals = sorted((int(n["start"]), int(n.get("end") or (n["start"] + n.get("duration", 350)))) for n in self.records)
        merged = []
        for start, end in intervals:
            if merged and start <= merged[-1][1]: merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else: merged.append((start, end))
        if self.auto_rests and self.origin_ms is not None:
            p.setPen(white); p.setFont(QFont("Segoe UI Symbol", 18))
            for (_, previous_end), (next_start, _) in zip(merged, merged[1:]):
                gap_ms = next_start - previous_end
                if gap_ms >= beat_ms * 0.35:
                    x = 145 + int((previous_end - origin) / 1000 * self.pixels_per_second)
                    if gap_ms >= beat_ms * 3.5:
                        rest_symbol = "𝄻"  # whole-measure-length gap
                    elif gap_ms >= beat_ms * 1.75:
                        rest_symbol = "𝄼"  # half rest
                    elif gap_ms >= beat_ms * 0.8:
                        rest_symbol = "𝄽"  # quarter rest
                    else:
                        rest_symbol = "𝄾"  # eighth rest
                    p.drawText(x, treble_top + 34, rest_symbol)
        # Recording section markers are labelled vertical guides on the score.
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        for marker in self.markers:
            mx = 145 + int((int(marker.get("time", origin)) - origin) / 1000 * self.pixels_per_second)
            p.setPen(QPen(Qt.GlobalColor.cyan, 1.2, Qt.PenStyle.DashLine))
            p.drawLine(mx, treble_top - 28, mx, bass_top + 55)
            p.setPen(QPen(Qt.GlobalColor.cyan, 1))
            p.drawText(mx + 4, treble_top - 12, str(marker.get("label", "Section")))
        # Sustain pedal spans are drawn as conventional Ped. and release marks.
        pedal_down = None
        p.setPen(QPen(Qt.GlobalColor.white, 1.2)); p.setFont(QFont("Times New Roman", 13, QFont.Weight.Bold))
        for pedal in sorted(self.pedals, key=lambda v: v["time"]):
            x = 145 + int((pedal["time"] - origin) / 1000 * self.pixels_per_second)
            if pedal["down"]:
                pedal_down = x; p.drawText(x, 375, "Ped.")
            else:
                if pedal_down is not None:
                    p.drawLine(pedal_down + 2, 380, x - 3, 380)
                p.drawText(x - 2, 375, "*"); pedal_down = None
        if pedal_down is not None:
            p.drawLine(pedal_down + 2, 380, min(self.width() - 20, pedal_down + 180), 380)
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
        super().__init__(); self.setWindowTitle("NoteFlow — Live Piano Transcription"); self.resize(1250, 820); self.setMinimumSize(900, 620)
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
        self.apply_edit_button = QPushButton("Apply note edit"); self.apply_edit_button.setEnabled(False); self.apply_edit_button.clicked.connect(self.apply_note_edit)
        self.delete_note_button = QPushButton("Delete selected note"); self.delete_note_button.setEnabled(False); self.delete_note_button.clicked.connect(self.delete_selected_note)
        edit_controls.addWidget(self.apply_edit_button); edit_controls.addWidget(self.delete_note_button)
        self.tie_button = QPushButton("Start tie"); self.tie_button.setEnabled(False); self.tie_button.clicked.connect(self.toggle_tie)
        self.remove_tie_button = QPushButton("Remove tie"); self.remove_tie_button.setEnabled(False); self.remove_tie_button.clicked.connect(self.remove_selected_tie)
        edit_controls.addWidget(self.tie_button); edit_controls.addWidget(self.remove_tie_button); edit_controls.addStretch(1)
        ll.addLayout(edit_controls)
        self.piano_roll = PianoRollView()
        self.tabs.addTab(self.piano_roll, "Piano roll")
        self.chord_label = QLabel("Chord recognition: waiting for notes")
        self.chord_label.setObjectName("muted")
        ll.addWidget(self.chord_label)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(False); self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded); self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
            self.pending.setdefault((event.channel,event.note),[]).append(len(self.staff.records)); self.staff.add_event(event)
        elif event.kind == "note_off" and not self.paused: self.staff.add_event(event)
        elif event.kind in ("sustain_on","sustain_off") and not self.paused: self.staff.add_event(event)
        self.refresh_intelligence_views()
        self.autosave_current_take()
        self.scroll.horizontalScrollBar().setValue(self.scroll.horizontalScrollBar().maximum())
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
        else:
            self.edit_pitch_box.setValue(60)
            self.edit_duration_box.setValue(350)

    def apply_note_edit(self) -> None:
        self.staff.update_selected_note(self.edit_pitch_box.value(), self.edit_duration_box.value())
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
        if not self.current_take_id or (not self.staff.records and not self.staff.pedals): return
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
        if self.recording_active or self.count_in_remaining: self.toggle_recording()
        path = self.selected_take_path()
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
            data=json.loads(path.read_text(encoding="utf-8")); self.current_take_id = None; self.staff.load_data(data); self.refresh_intelligence_views(); self.tempo_bpm=int(data.get("tempo_bpm",120)); self.time_signature=data.get("time_signature","4/4"); self.quantisation=data.get("quantisation","None"); self.key_signature=data.get("key_signature","C major"); self.tempo_box.setValue(self.tempo_bpm); self.time_signature_box.setCurrentText(self.time_signature); self.quantisation_box.setCurrentText(self.quantisation); self.key_box.setCurrentText(self.key_signature); self.staff.tempo_bpm=self.tempo_bpm; self.staff.time_signature=self.time_signature; self.staff.quantisation=self.quantisation; self.staff.key_signature=self.key_signature; self.auto_rests=bool(data.get("auto_rests",True)); self.staff.auto_rests=self.auto_rests; self.rests_button.setChecked(self.auto_rests); self.count=len(data.get("notes",[])); self.event_label.setText(f"Notes in sheet: {self.count}"); self.tabs.setCurrentIndex(0); self.scroll.horizontalScrollBar().setValue(0); self.set_status(f"Opened '{data.get('title',item.text())}'.")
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
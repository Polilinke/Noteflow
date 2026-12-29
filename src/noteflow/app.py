"""PySide6 desktop interface for NoteFlow."""

from __future__ import annotations

import asyncio
import threading
import traceback
from collections import deque

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QPainter, QPen, QBrush
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow,
    QPushButton, QVBoxLayout, QWidget,
)

from noteflow.ble_midi import BleMidiConnection, MidiEvent
from noteflow.notation import note_name, staff_position


class StaffView(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(270)
        self.notes: deque[int] = deque(maxlen=18)

    def add_note(self, pitch: int) -> None:
        self.notes.append(pitch)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setPen(QPen(Qt.GlobalColor.white, 1))
        painter.setFont(QFont("Segoe UI", 10))
        painter.drawText(18, 25, "LIVE GRAND STAFF  ·  PITCH PREVIEW")

        left, right = 70, self.width() - 24
        top = 65
        spacing = 12
        # Treble staff and bass staff.
        for base in (top, top + 105):
            for line in range(5):
                y = base + line * spacing
                painter.drawLine(left, y, right, y)
        painter.setFont(QFont("Segoe UI Symbol", 29))
        painter.drawText(22, top + 42, "𝄞")
        painter.drawText(22, top + 147, "𝄢")
        painter.setFont(QFont("Segoe UI", 8))
        painter.drawText(left, top + 72, "Treble")
        painter.drawText(left, top + 177, "Bass")

        # Display the most recent pitches on their corresponding staff.
        visible = list(self.notes)[-12:]
        for index, pitch in enumerate(visible):
            clef, step = staff_position(pitch)
            base = top + 48 if clef == "treble" else top + 153
            x = right - (len(visible) - index - 1) * 42
            y = base - step * (spacing / 2)
            painter.setPen(QPen(Qt.GlobalColor.white, 1.4))
            painter.setBrush(QBrush(Qt.GlobalColor.white))
            painter.drawEllipse(int(x - 6), int(y - 4), 12, 8)
            painter.setPen(QPen(Qt.GlobalColor.cyan, 1))
            painter.drawText(int(x - 18), int(y - 10), note_name(pitch))
        painter.end()


class MidiWorker(QThread):
    status = Signal(str)
    devices = Signal(object)
    note = Signal(object)
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.connection: BleMidiConnection | None = None
        self.address: str | None = None
        self._command: asyncio.Queue | None = None
        self._connect_task: asyncio.Task | None = None

    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._command = asyncio.Queue()
        self.connection = BleMidiConnection(self.note.emit, self.status.emit)
        while True:
            command, value = await self._command.get()
            try:
                if command == "scan":
                    self.devices.emit(await self.connection.scan())
                    self.status.emit("Scan complete. Select your RP107 MIDI device.")
                elif command == "connect":
                    self.address = value
                    if self._connect_task and not self._connect_task.done():
                        self.status.emit("Already connecting or connected.")
                    else:
                        self._connect_task = asyncio.create_task(self._connect(value))
                elif command == "disconnect":
                    await self.connection.disconnect()
                elif command == "stop":
                    await self.connection.disconnect()
                    break
            except Exception as exc:
                print(f"NoteFlow worker error: {type(exc).__name__}: {exc}", flush=True)
                traceback.print_exc()
                self.error.emit(f"{type(exc).__name__}: {exc}")

    async def _connect(self, address: str) -> None:
        try:
            await self.connection.connect(address)
        except Exception as exc:
            print(f"NoteFlow Bluetooth connection error: {type(exc).__name__}: {exc}", flush=True)
            traceback.print_exc()
            self.error.emit(f"{type(exc).__name__}: {exc}")

    def send(self, command: str, value=None) -> None:
        if self.loop and self._command:
            asyncio.run_coroutine_threadsafe(self._command.put((command, value)), self.loop)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("NoteFlow — Live Piano Transcription")
        self.resize(1050, 700)
        self.setMinimumSize(780, 560)
        self.worker = MidiWorker()
        self.worker.status.connect(self.set_status)
        self.worker.devices.connect(self.show_devices)
        self.worker.note.connect(self.show_note)
        self.worker.error.connect(self.show_error)
        self.worker.start()

        root = QWidget()
        root.setStyleSheet("""
            QWidget { background: #08111d; color: #e8f1fb; font-family: 'Segoe UI'; }
            QLabel#muted { color: #91a4ba; }
            QPushButton, QComboBox { background: #13263a; border: 1px solid #28435e; border-radius: 8px; padding: 10px 14px; }
            QPushButton:hover { background: #1b3853; }
        """)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        heading = QLabel("NoteFlow")
        heading.setStyleSheet("font-size: 30px; font-weight: 700; color: #f3f7fc;")
        subtitle = QLabel("Live Bluetooth MIDI transcription · Roland RP107")
        subtitle.setObjectName("muted")
        layout.addWidget(heading)
        layout.addWidget(subtitle)

        controls = QHBoxLayout()
        self.scan_button = QPushButton("Scan for piano")
        self.scan_button.clicked.connect(lambda: self.worker.send("scan"))
        self.device_box = QComboBox()
        self.device_box.setMinimumWidth(280)
        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self.connect_device)
        self.disconnect_button = QPushButton("Disconnect")
        self.disconnect_button.clicked.connect(lambda: self.worker.send("disconnect"))
        controls.addWidget(self.scan_button)
        controls.addWidget(self.device_box, 1)
        controls.addWidget(self.connect_button)
        controls.addWidget(self.disconnect_button)
        layout.addLayout(controls)

        self.staff = StaffView()
        self.staff.setStyleSheet("background: #0d1a29; border: 1px solid #20364c; border-radius: 12px;")
        layout.addWidget(self.staff, 1)

        self.latest = QLabel("Waiting for MIDI input")
        self.latest.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.latest.setStyleSheet("font-size: 24px; font-weight: 600; color: #6ee7d8; padding: 12px;")
        layout.addWidget(self.latest)

        self.event_label = QLabel("Notes received: 0")
        self.event_label.setObjectName("muted")
        layout.addWidget(self.event_label)

        self.pedal_label = QLabel("Sustain pedal: released")
        self.pedal_label.setObjectName("muted")
        layout.addWidget(self.pedal_label)
        self.status_label = QLabel("Ready · Turn on Bluetooth, then scan for your RP107.")
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)
        self.setCentralWidget(root)
        self.count = 0

    def connect_device(self) -> None:
        address = self.device_box.currentData()
        if address:
            self.worker.send("connect", address)

    def show_devices(self, devices) -> None:
        self.device_box.clear()
        for name, address in devices:
            self.device_box.addItem(f"{name}  ·  {address}", address)
        if not devices:
            self.set_status("No matching device found. Wake the piano and scan again.")

    def show_note(self, event: MidiEvent) -> None:
        if event.kind == "sustain_on":
            self.pedal_label.setText("Sustain pedal: pressed")
            self.pedal_label.setStyleSheet("color: #6ee7d8; font-weight: 600;")
            return
        if event.kind == "sustain_off":
            self.pedal_label.setText("Sustain pedal: released")
            self.pedal_label.setStyleSheet("")
            return
        if event.kind != "note_on":
            return
        self.count += 1
        name = note_name(event.note)
        self.latest.setText(f"{name}  ·  velocity {event.velocity}")
        self.event_label.setText(f"Notes received: {self.count}")
        self.staff.add_note(event.note)

    def set_status(self, message: str) -> None:
        self.status_label.setText(message)

    def show_error(self, message: str) -> None:
        self.status_label.setText(f"Error: {message}")

    def closeEvent(self, event) -> None:
        self.worker.send("stop")
        self.worker.wait(2500)
        super().closeEvent(event)


def main() -> None:
    app = QApplication([])
    window = MainWindow()
    window.show()
    app.exec()


if __name__ == "__main__":
    main()

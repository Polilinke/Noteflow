# NoteFlow

A Windows desktop piano transcription MVP for the Roland RP107, using Bluetooth Low Energy MIDI (BLE-MIDI).

## MVP scope

- Scan for nearby BLE-MIDI devices and connect to the Roland RP107.
- Receive MIDI note-on/note-off events wirelessly.
- Show incoming notes and a basic live grand-staff pitch display.
- No microphone transcription, cloud account, subscription, or paid service.

This first milestone focuses on proving the Bluetooth MIDI connection and correctly receiving note events. Rhythm quantisation, enharmonic spelling, key signatures, notation editing, recording, and PDF/MusicXML export are later milestones.

## Technology

- Python 3.11+
- PySide6 desktop UI
- Bleak for Windows Bluetooth LE GATT
- Standard BLE-MIDI service and characteristic UUIDs

## Run on Windows

1. Install Python 3.11 or newer.
2. Open a terminal in this repository.
3. Create and activate a virtual environment:
   `py -3.11 -m venv .venv`
   `.venv\\Scripts\\activate`
4. Install dependencies:
   `python -m pip install -e .`
5. Launch:
   `python -m noteflow`

Make sure Bluetooth is enabled in Windows. Pair/connect from inside NoteFlow; do not select the RP107 Audio endpoint when looking for MIDI. The RP107 exposes separate audio and MIDI functions.

## Bluetooth notes

BLE-MIDI uses the MIDI Bluetooth SIG GATT service UUID `03B80E5A-EDE8-4B33-A751-6CE34EC4C700` and characteristic UUID `7772E5DB-3868-4112-A1A9-F2669D106BF3`. NoteFlow scans for BLE peripherals and checks for that service rather than assuming every device named RP107 is a MIDI endpoint.

## Current status

Initial MVP scaffold. Hardware testing with an RP107 is still required before claiming reliable connection across Windows Bluetooth drivers.

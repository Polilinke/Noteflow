# NoteFlow

A Windows desktop piano transcription MVP for the Roland RP107, using Bluetooth Low Energy MIDI (BLE-MIDI).

## MVP scope

- Scan for nearby BLE-MIDI devices and connect to the Roland RP107.
- Receive MIDI note-on/note-off events wirelessly.
- Show incoming notes and a basic live grand-staff pitch display.
- No microphone transcription, cloud account, subscription, or paid service.

This first milestone focuses on proving the Bluetooth MIDI connection and correctly receiving note events. Rhythm quantisation, enharmonic spelling, key signatures, notation editing, recording, and PDF/MusicXML export are later milestones.

## Musical intelligence

- A piano-roll companion visualises MIDI pitch, timing, note duration, and velocity.
- Chord recognition labels common triads and extended chords when their notes begin within a short timing window.
- MIDI velocity is translated into approximate dynamic markings from ppp through fff. These are estimates, not acoustic loudness measurements.
- Original MIDI timestamps are retained; the piano roll does not rewrite or quantise the source events.

## Recording management

- Each recording session is stored as a separate take; starting a new take does not overwrite earlier takes.
- Takes are automatically saved to the local application data folder while recording, using atomic file replacement.
- On an unexpected shutdown, NoteFlow offers to recover the latest autosaved take at the next launch.
- The Recording takes tab lists each take with its name, creation date, duration, and note count. Takes can be opened, renamed, or deleted.
- Add Intro, Verse, Pre-Chorus, Chorus, Bridge, Outro, or custom section markers while recording. Markers are saved with the take and displayed on the grand staff.
- A normal application shutdown removes the crash-recovery prompt file; the saved take itself remains in the take library.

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

## Export

- Export the visible engraved grand staff to multipage A4 PDF.
- Export the score as MusicXML with piano grand-staff setup, key/time signature, tempo, note values, simultaneous chord tones, ties, articulations, and explicit dynamics.
- Export the captured performance as Standard MIDI with tempo, time signature, key signature, channels, velocities, note timing, tied-note continuity, and sustain-pedal controller events.
- Export the engraved page as PNG or SVG.
- MusicXML rhythm/rest inference is still approximate; rests and some advanced engraving details are not yet fully represented as editable MusicXML events.

## Notation engraving

- Note values are classified from the recorded duration and current tempo, with whole, half, quarter, eighth, sixteenth, and thirty-second note handling.
- Beam and flag counts follow the inferred note value; grouped short notes share primary and secondary/tertiary beams where appropriate. Compound 6/8, 9/8, and 12/8 grouping uses dotted-quarter beats.
- The score applies display-only spacing between crowded onsets. Raw MIDI timestamps and piano-roll timing are not changed.
- Chord seconds receive offset noteheads so adjacent pitches remain readable.
- Select a note and use the editor controls to add staccato, accent, tenuto, or marcato articulation, and an explicit ppp–fff dynamic marking. Auto dynamics remain based on MIDI velocity.
- Automatic rests use the inferred silence length to choose a rest glyph. Rhythm and rest values are estimates until the user edits the score.

## Transcription reliability work

- Note-on and note-off matching uses both MIDI channel and pitch, so a note-off cannot accidentally close a same-pitch note on another channel.
- Repeated overlapping notes of the same pitch are closed oldest-first, and short note durations are preserved rather than forced to a 90 ms minimum.
- Piano-roll note opacity now reflects MIDI velocity.
- Dynamic-marking tests cover the full ppp-to-fff velocity range.
- The project has a GitHub Actions test workflow for Windows and Linux, including source compilation and the pytest suite.

## Current status

The app includes BLE-MIDI capture, recording controls, take management and recovery, section markers, score editing, piano-roll display, chord recognition, and approximate MIDI-velocity dynamics. These reliability changes are committed, but a passing CI run and hardware testing with the RP107 and Windows Bluetooth drivers are still required before they can be considered verified.

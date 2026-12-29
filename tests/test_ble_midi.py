from noteflow.ble_midi import decode_ble_midi_packet


def test_note_on_packet():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0x90, 60, 100]))
    assert len(events) == 1
    assert events[0].kind == "note_on"
    assert events[0].note == 60
    assert events[0].velocity == 100


def test_note_off_packet():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0x80, 60, 0]))
    assert len(events) == 1
    assert events[0].kind == "note_off"
    assert events[0].note == 60


def test_zero_velocity_note_on_is_note_off():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0x90, 64, 0]))
    assert len(events) == 1
    assert events[0].kind == "note_off"


def test_sustain_pedal_press():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0xB0, 64, 127]))
    assert len(events) == 1
    assert events[0].kind == "sustain_on"
    assert events[0].velocity == 127


def test_sustain_pedal_release():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0xB0, 64, 0]))
    assert len(events) == 1
    assert events[0].kind == "sustain_off"
    assert events[0].velocity == 0


def test_other_control_change_is_ignored():
    events = decode_ble_midi_packet(bytes([0x80, 0x80, 0xB0, 1, 90]))
    assert events == []


def test_rejects_non_ble_midi_header():
    assert decode_ble_midi_packet(bytes([0x01, 0x80, 0x90, 60, 90])) == []

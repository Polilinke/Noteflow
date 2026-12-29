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


def test_rejects_non_ble_midi_header():
    assert decode_ble_midi_packet(bytes([0x01, 0x80, 0x90, 60, 90])) == []

"""BLE-MIDI discovery, connection, and packet decoding."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Callable

from bleak import BleakClient, BleakScanner

MIDI_SERVICE_UUID = "03b80e5a-ede8-4b33-a751-6ce34ec4c700"
MIDI_CHARACTERISTIC_UUID = "7772e5db-3868-4112-a1a9-f2669d106bf3"
SUSTAIN_PEDAL_CC = 64


@dataclass(frozen=True)
class MidiEvent:
    kind: str
    channel: int
    note: int
    velocity: int
    timestamp_ms: int


def decode_ble_midi_packet(data: bytes) -> list[MidiEvent]:
    """Decode common BLE-MIDI channel-voice messages, including sustain pedal."""
    if len(data) < 3:
        return []

    events: list[MidiEvent] = []
    packet_time = int(time.time() * 1000)
    if data[0] & 0x80 == 0:
        return []
    i = 1

    while i < len(data):
        # Each MIDI message is preceded by a BLE-MIDI timestamp.
        if data[i] & 0x80 == 0:
            break
        i += 1
        if i >= len(data):
            break

        status = data[i]
        if status & 0x80 == 0:
            break
        i += 1
        command = status & 0xF0
        channel = status & 0x0F

        if command in (0x80, 0x90):
            if i + 1 >= len(data):
                break
            note = data[i] & 0x7F
            velocity = data[i + 1] & 0x7F
            i += 2
            if command == 0x80 or velocity == 0:
                events.append(MidiEvent("note_off", channel, note, velocity, packet_time))
            else:
                events.append(MidiEvent("note_on", channel, note, velocity, packet_time))
        elif command == 0xB0:
            if i + 1 >= len(data):
                break
            controller = data[i] & 0x7F
            value = data[i + 1] & 0x7F
            i += 2
            if controller == SUSTAIN_PEDAL_CC:
                kind = "sustain_on" if value >= 64 else "sustain_off"
                events.append(MidiEvent(kind, channel, controller, value, packet_time))
        elif command in (0xC0, 0xD0):
            i += 1
        elif command in (0xA0, 0xE0):
            i += 2
        else:
            break

    return events


class BleMidiConnection:
    """Async BLE-MIDI client. Callbacks run on the asyncio worker thread."""

    def __init__(self, on_event: Callable[[MidiEvent], None], on_status: Callable[[str], None]):
        self.on_event = on_event
        self.on_status = on_status
        self._client: BleakClient | None = None
        self._stop = asyncio.Event()

    async def scan(self) -> list[tuple[str, str]]:
        self.on_status("Scanning for Bluetooth MIDI devices…")
        devices = await BleakScanner.discover(timeout=6.0, return_adv=True)
        found: list[tuple[str, str]] = []
        for address, pair in devices.items():
            device, advertisement = pair
            name = device.name or advertisement.local_name or "Unknown device"
            service_uuids = {u.lower() for u in (advertisement.service_uuids or [])}
            if MIDI_SERVICE_UUID in service_uuids or "rp107" in name.lower():
                found.append((name, address))
        return found

    async def connect(self, address: str) -> None:
        self.on_status("Connecting to piano…")
        self._stop.clear()
        self._client = BleakClient(address)
        await self._client.connect(timeout=20.0)
        if not self._client.is_connected:
            raise RuntimeError("Windows could not establish the Bluetooth connection.")

        # Bleak discovers GATT services during connect; access the services property.
        services = self._client.services
        characteristic = None
        for service in services:
            if service.uuid.lower() == MIDI_SERVICE_UUID:
                for char in service.characteristics:
                    if char.uuid.lower() == MIDI_CHARACTERISTIC_UUID:
                        characteristic = char
                        break
        if characteristic is None:
            await self._client.disconnect()
            raise RuntimeError("The device connected, but its BLE-MIDI service was not found. Make sure you selected RP107 MIDI, not RP107 Audio.")

        def notification_handler(_sender: int, payload: bytearray) -> None:
            for event in decode_ble_midi_packet(bytes(payload)):
                self.on_event(event)

        await self._client.start_notify(characteristic, notification_handler)
        self.on_status("Connected — play a note on your RP107.")
        while self._client.is_connected and not self._stop.is_set():
            await asyncio.sleep(0.2)

    async def disconnect(self) -> None:
        self._stop.set()
        if self._client and self._client.is_connected:
            await self._client.disconnect()
        self._client = None
        self.on_status("Disconnected")

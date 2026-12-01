"""Encode touch snapshots as OSC bundles for TUIO 1.1 and TUIO 2.0."""

import math
import secrets
import struct
import time


def osc_string(value):
    encoded = value.encode("ascii") + b"\0"
    return encoded + bytes(-len(encoded) % 4)


def osc_message(address, tags, *values):
    if len(tags) != len(values):
        raise ValueError("OSC arguments must match their type tags")
    result = [osc_string(address), osc_string("," + tags)]
    for tag, value in zip(tags, values):
        if tag == "s":
            result.append(osc_string(value))
        else:
            result.append(struct.pack(">" + {"i": "I", "f": "f", "t": "Q"}[tag], value))
    return b"".join(result)


def bundle(messages):
    return b"#bundle\0" + struct.pack(">Q", 1) + b"".join(
        struct.pack(">I", len(message)) + message for message in messages
    )


def ntp_timestamp():
    seconds, nanos = divmod(time.time_ns(), 1_000_000_000)
    return (((seconds + 2_208_988_800) & 0xFFFFFFFF) << 32) | (nanos << 32) // 1_000_000_000


def encode(config, contacts, next_sequence):
    ids = list(contacts)
    if config["protocol"] == "1.1":
        address = "/tuio/2Dcur"
        alive = osc_message(address, "s" + "i" * len(ids), "alive", *ids)
        updates = [
            osc_message(address, "sifffff", "set", sid, *motion)
            for sid, motion in contacts.items()
        ]
        # All parts of a TUIO 1.1 frame share the same sequence ID.
        trailer = osc_message(address, "si", "fseq", next_sequence())
        overhead = len(bundle([alive, trailer]))
        room = (1400 - overhead) // (len(updates[0]) + 4) if updates else 1
        for offset in range(0, max(1, len(updates)), room):
            yield bundle([alive, *updates[offset : offset + room], trailer])
    else:
        alive = osc_message("/tuio2/alv", "i" * len(ids), *ids)
        dims = (config["surface_width"] << 16) | config["surface_height"]
        stamp = ntp_timestamp()
        updates = [
            osc_message("/tuio2/ptr", "iiiffffff", sid, 1, 0, *motion[:2], 0.0, 0.0, 0.0, 1.0)
            for sid, motion in contacts.items()
        ]
        frame = osc_message("/tuio2/frm", "itis", next_sequence(), stamp, dims, "USB2TUIO:0")
        overhead = len(bundle([frame, alive]))
        room = (1400 - overhead) // (len(updates[0]) + 4) if updates else 1
        for offset in range(0, max(1, len(updates)), room):
            if offset:
                frame = osc_message("/tuio2/frm", "itis", next_sequence(), stamp, dims, "USB2TUIO:0")
            yield bundle([frame, *updates[offset : offset + room], alive])


class Sessions:
    def __init__(self):
        self.contacts = {}
        self.counter = secrets.randbelow(0x7FFFFFFF)

    def update(self, points, config, now):
        current = {}
        for key, (x, y) in points.items():
            if config["swap_xy"]:
                x, y = y, x
            x = 1 - x if config["flip_x"] else x
            y = 1 - y if config["flip_y"] else y
            vx = vy = accel = 0.0
            if key in self.contacts:
                sid, old_x, old_y, old_vx, old_vy, sampled = self.contacts[key]
                dt = max(0.001, now - sampled)
                vx, vy = (x - old_x) / dt, (y - old_y) / dt
                accel = (math.hypot(vx, vy) - math.hypot(old_vx, old_vy)) / dt
            else:
                self.counter = self.counter % 0x7FFFFFFF + 1
                sid = self.counter
            current[key] = (sid, x, y, vx, vy, now)
            yield sid, (x, y, vx, vy, accel)
        self.contacts = current

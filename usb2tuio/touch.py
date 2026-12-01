"""Read one USB touchscreen from the Linux input subsystem."""

import errno
import os
import struct
import sys
import sysconfig
from pathlib import Path

if os.name == "posix":
    from fcntl import ioctl

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
ABS_X, ABS_Y = 0, 1
MT_SLOT, MT_X, MT_Y, MT_ID = 0x2F, 0x35, 0x36, 0x39
BTN_TOUCH, BUS_USB, PROP_DIRECT = 0x14A, 3, 1
MACHINE = os.uname().machine.lower() if os.name == "posix" else ""
MULTIARCH = sysconfig.get_config_var("MULTIARCH") or ""
# The evdev x32 ABI uses 64-bit time fields despite its 32-bit C long.
INPUT_EVENT = struct.Struct("@qqHHi" if MULTIARCH.endswith("x32") else "@llHHi")
WORD_BYTES = struct.calcsize("@L")


def ioctl_request(number, size, machine=MACHINE):
    """Build Linux EVIOCG requests using the architecture's UAPI layout."""
    if machine.startswith(("alpha", "mips", "ppc", "powerpc", "sparc")):
        direction = 2 << 29
    elif machine.startswith(("parisc", "hppa")):
        direction = 1 << 30
    else:
        direction = 2 << 30
    return direction | (size << 16) | (ord("E") << 8) | number


def read_ioctl(fd, number, size, data=None):
    buffer = bytearray(size) if data is None else bytearray(data)
    ioctl(fd, ioctl_request(number, size), buffer)
    return buffer


def has_bit(bits, code):
    word, bit = divmod(code, WORD_BYTES * 8)
    offset = word * WORD_BYTES
    value = int.from_bytes(bits[offset:offset + WORD_BYTES], sys.byteorder)
    return bool(value & (1 << bit))


class ContactTracker:
    def __init__(self, ranges, multitouch, current_slot=0):
        self.ranges = ranges
        self.multitouch = multitouch
        self.slot = current_slot
        self.slots = {}
        self.touching = False
        self.single = {}
        self.dropped = False

    def event(self, kind, code, value):
        if kind == EV_SYN:
            if code == SYN_DROPPED:
                self.dropped = True
            if code == SYN_REPORT:
                return "resync" if self.dropped else "frame"
        elif not self.dropped:
            if self.multitouch and kind == EV_ABS:
                if code == MT_SLOT:
                    self.slot = value
                elif code in (MT_ID, MT_X, MT_Y):
                    slot = self.slots.setdefault(self.slot, {})
                    if code == MT_ID:
                        if value < 0:
                            slot.pop(MT_ID, None)
                        elif slot.get(MT_ID) != value:
                            # The kernel can reuse unchanged axis values in a slot.
                            slot[MT_ID] = value
                    else:
                        slot[code] = value
            elif not self.multitouch:
                if kind == EV_KEY and code == BTN_TOUCH:
                    self.touching = bool(value)
                elif kind == EV_ABS and code in (ABS_X, ABS_Y):
                    self.single[code] = value
        return None

    def points(self):
        x_code, y_code = (MT_X, MT_Y) if self.multitouch else (ABS_X, ABS_Y)
        states = (
            ((slot[MT_ID], slot) for slot in self.slots.values() if MT_ID in slot)
            if self.multitouch
            else ((0, self.single),) if self.touching else ()
        )
        x_min, x_max = self.ranges[0]
        y_min, y_max = self.ranges[1]
        return {
            key: (
                max(0.0, min(1.0, (state[x_code] - x_min) / (x_max - x_min))),
                max(0.0, min(1.0, (state[y_code] - y_min) / (y_max - y_min))),
            )
            for key, state in states
            if x_code in state and y_code in state
        }


class Device:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            bus, self.vendor, self.product, _ = struct.unpack(
                "@HHHH", read_ioctl(self.fd, 0x02, 8)
            )
            if bus != BUS_USB:
                raise ValueError("not a USB input device")
            axes = read_ioctl(self.fd, 0x20 + EV_ABS, 8)
            keys = read_ioctl(self.fd, 0x20 + EV_KEY, 96)
            props = read_ioctl(self.fd, 0x09, 8)
            devnum = os.fstat(self.fd).st_rdev
            udev_path = Path(f"/run/udev/data/c{os.major(devnum)}:{os.minor(devnum)}")
            try:
                udev = set(udev_path.read_text(encoding="utf-8").splitlines())
            except OSError:
                udev = set()
            if "E:ID_INPUT_TOUCHPAD=1" in udev:
                raise ValueError("touchpad")
            mt = all(has_bit(axes, code) for code in (MT_SLOT, MT_X, MT_Y, MT_ID))
            single = all(has_bit(axes, code) for code in (ABS_X, ABS_Y))
            direct = has_bit(props, PROP_DIRECT) or "E:ID_INPUT_TOUCHSCREEN=1" in udev
            if not (mt or (single and (direct or has_bit(keys, BTN_TOUCH)))):
                raise ValueError("no supported touch coordinates")
            self.priority = (direct, mt)
            raw_name = read_ioctl(self.fd, 0x06, 256).split(b"\0", 1)[0]
            self.name = raw_name.decode("utf-8", errors="replace")
            self.resync(mt)
        except BaseException:
            os.close(self.fd)
            raise

    def absinfo(self, code):
        return struct.unpack("@6i", read_ioctl(self.fd, 0x40 + code, 24))

    def resync(self, mt):
        x_code, y_code = (MT_X, MT_Y) if mt else (ABS_X, ABS_Y)
        x, x_min, x_max, *_ = self.absinfo(x_code)
        y, y_min, y_max, *_ = self.absinfo(y_code)
        if x_max <= x_min or y_max <= y_min:
            raise ValueError("invalid input coordinate range")
        current_slot, _, last_slot, *_ = self.absinfo(MT_SLOT) if mt else (0, 0, 0)
        self.tracker = ContactTracker(((x_min, x_max), (y_min, y_max)), mt, current_slot)
        if mt:
            if not 0 <= last_slot <= 255:
                raise ValueError("invalid input slot count")
            size = 4 * (last_slot + 2)
            for code in (MT_ID, MT_X, MT_Y):
                request = struct.pack("@i", code) + bytes(size - 4)
                values = struct.unpack(f"@{last_slot + 2}i", read_ioctl(self.fd, 0x0A, size, request))
                for slot, value in enumerate(values[1:]):
                    if code == MT_ID and value < 0:
                        continue
                    self.tracker.slots.setdefault(slot, {})[code] = value
        else:
            self.tracker.single = {ABS_X: x, ABS_Y: y}
            self.tracker.touching = has_bit(read_ioctl(self.fd, 0x18, 96), BTN_TOUCH)

    def frames(self):
        try:
            data = os.read(self.fd, INPUT_EVENT.size * 128)
        except BlockingIOError:
            return
        if not data:
            raise OSError(errno.ENODEV, "touchscreen disconnected")
        for _, _, kind, code, value in INPUT_EVENT.iter_unpack(data):
            result = self.tracker.event(kind, code, value)
            if result == "resync":
                # Discard the rest of the stale batch. The ioctls take a fresh snapshot.
                self.resync(self.tracker.multitouch)
                yield {}, True
                yield self.tracker.points(), True
                break
            if result == "frame":
                yield self.tracker.points(), False

    def close(self):
        os.close(self.fd)

    def info(self):
        return {
            "name": self.name,
            "id": f"{self.vendor:04x}:{self.product:04x}",
            "path": str(self.path),
            "multitouch": self.tracker.multitouch,
        }


def find_device():
    best = None
    for path in sorted(Path("/dev/input").glob("event*")):
        try:
            device = Device(path)
        except (OSError, ValueError):
            continue
        if best is None or device.priority > best.priority:
            if best is not None:
                best.close()
            best = device
        else:
            device.close()
    return best

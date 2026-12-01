"""USB touchscreen to TUIO bridge and local administration panel."""

import argparse
import ipaddress
import json
import logging
import math
import os
import pkgutil
import secrets
import select
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .touch import find_device
from .tuio import Sessions, encode

DEFAULTS = {
    "target_host": "",
    "target_port": 3333,
    "protocol": "1.1",
    "flip_x": False,
    "flip_y": False,
    "swap_xy": False,
    "surface_width": 1920,
    "surface_height": 1080,
}
HOSTNAME = socket.gethostname().split(".")[0].lower()
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/ui.css": ("ui.css", "text/css; charset=utf-8"),
    "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
}


def validated(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULTS):
        raise ValueError("Неполный набор параметров.")
    host = data["target_host"]
    if not isinstance(host, str):
        raise ValueError("Укажите IPv4-адрес получателя TUIO.")
    host = host.strip()
    if host:
        try:
            address = ipaddress.IPv4Address(host)
            if address.is_unspecified or address.is_multicast or host == "255.255.255.255":
                raise ValueError()
        except ValueError as exc:
            raise ValueError("Укажите IPv4-адрес получателя TUIO.") from exc
    for key in ("target_port", "surface_width", "surface_height"):
        if type(data[key]) is not int or not 1 <= data[key] <= 65535:
            raise ValueError("Порт, ширина и высота должны быть целыми числами от 1 до 65535.")
    for key in ("flip_x", "flip_y", "swap_xy"):
        if type(data[key]) is not bool:
            raise ValueError("Некорректные параметры осей.")
    if data["protocol"] not in ("1.1", "2.0"):
        raise ValueError("Выберите TUIO 1.1 или 2.0.")
    return {**data, "target_host": host}


def save_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Sequence:
    """Reserve frame IDs in blocks so restarts still advance the receiver."""

    def __init__(self, path):
        self.path = path
        try:
            self.value = int(path.read_text(encoding="ascii"))
        except FileNotFoundError:
            self.value = 0
        self.ceiling = self.value

    def next(self):
        if self.value >= 0x7FFFFFFF:
            self.value = self.ceiling = 0
        if self.value >= self.ceiling:
            ceiling = min(0x7FFFFFFF, self.value + 65536)
            save_atomic(self.path, ceiling)
            self.ceiling = ceiling
        self.value += 1
        return self.value


def local_addresses():
    if os.name != "posix":
        return []
    try:
        output = subprocess.check_output(
            ["ip", "-j", "-4", "address", "show", "scope", "global"], timeout=1
        )
        return [
            {"interface": interface["ifname"], "address": address["local"]}
            for interface in json.loads(output)
            for address in interface["addr_info"]
        ]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


class State:
    def __init__(self, config_path):
        self.path = config_path
        self.lock = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        try:
            self.config = validated({**DEFAULTS, **json.loads(config_path.read_bytes())})
        except FileNotFoundError:
            self.config = DEFAULTS.copy()
        except (TypeError, ValueError):
            logging.exception("Invalid saved config, using defaults")
            self.config = DEFAULTS.copy()
        self.request_test = False
        self.status = {
            "addresses": [], "device": None, "points": [], "testing": False,
            "packets": 0, "send_error": "",
        }

    def save(self, data):
        config = validated(data)
        with self.lock:
            save_atomic(self.path, config)
            self.config = config
            return config

    def test(self):
        with self.lock:
            if not self.config["target_host"]:
                raise ValueError("Сохраните Target host перед тестом.")
            if self.request_test or self.status["testing"] or self.status["points"]:
                raise ValueError("Дождитесь окончания теста и уберите руки с рамки.")
            self.request_test = True


class Bridge:
    def __init__(self, state):
        self.state = state
        self.sequence = Sequence(state.path.with_name(state.path.stem + ".sequence"))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sessions = Sessions()
        self.contacts = {}
        self.last_send = 0.0
        self.packets = 0
        self.send_error = ""
        self.config = state.config

    def send(self, contacts):
        self.last_send = time.monotonic()
        target = self.config["target_host"]
        if not target:
            self.send_error = ""
            return
        try:
            for packet in encode(self.config, contacts, self.sequence.next):
                self.sock.sendto(packet, (target, self.config["target_port"]))
                self.packets += 1
            self.send_error = ""
        except OSError as exc:
            if str(exc) != self.send_error:
                logging.warning("TUIO output: %s", exc)
            self.send_error = str(exc)

    def publish(self, raw, now):
        self.contacts = dict(self.sessions.update(raw, self.config, now))
        self.send(self.contacts)

    def run(self, stop):
        device = None
        addresses = []
        test_start = None
        raw = {}
        next_scan = next_network = 0.0
        self.send({})
        try:
            while not stop.is_set():
                now = time.monotonic()
                with self.state.lock:
                    config = self.state.config
                    test = self.state.request_test
                    self.state.request_test = False
                if config != self.config:
                    self.send({})
                    self.send({})
                    self.config = config
                    test_start = None
                    self.sessions.contacts.clear()
                    self.publish(raw, now)
                if now >= next_network:
                    next_network = now + 3
                    addresses = local_addresses()
                if device is None and now >= next_scan:
                    next_scan = now + 1
                    device = find_device()
                    if device is not None:
                        logging.info("USB touchscreen connected: %s", device.info())
                        raw = device.tracker.points()
                        if raw:
                            test_start = None
                            self.publish(raw, now)
                if test and not raw and test_start is None:
                    test_start = now
                if test_start is not None and now - self.last_send >= 0.035:
                    progress = (now - test_start) / 1.4
                    if progress >= 1:
                        test_start = None
                        self.publish({}, now)
                    else:
                        self.publish({-1: (0.18 + 0.64 * progress, 0.5 - 0.2 * math.sin(math.pi * progress))}, now)
                elif test_start is None and now - self.last_send >= (0.2 if self.contacts else 1):
                    self.send({sid: (*motion[:2], 0.0, 0.0, 0.0) for sid, motion in self.contacts.items()})

                with self.state.lock:
                    self.state.status = {
                        "addresses": addresses, "device": device.info() if device else None,
                        "points": [{"id": sid, "x": p[0], "y": p[1]} for sid, p in self.contacts.items()],
                        "testing": test_start is not None, "packets": self.packets,
                        "send_error": self.send_error,
                    }
                if device is None:
                    stop.wait(0.035 if test_start is not None else 0.1)
                    continue
                try:
                    if select.select([device.fd], [], [], 0.035 if test_start is not None else 0.05)[0]:
                        for points, force in device.frames():
                            if force or points != raw:
                                raw = points
                                test_start = None
                                self.publish(raw, time.monotonic())
                except (OSError, ValueError) as exc:
                    logging.info("USB touchscreen unavailable: %s", exc)
                    device.close()
                    device, raw = None, {}
                    test_start = None
                    self.publish({}, time.monotonic())
        finally:
            self.send({})
            if device:
                device.close()
            self.sock.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "USB2TUIO"

    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, fmt, *args):
        pass

    def respond(self, code, body, mime):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            pass

    def reply(self, code, data):
        self.respond(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def valid_host(self):
        host = self.headers.get("Host", "").rpartition(":")[0] if ":" in self.headers.get("Host", "") else self.headers.get("Host", "")
        return host.lower().rstrip(".") in (
            self.connection.getsockname()[0], "localhost", HOSTNAME, HOSTNAME + ".local", "usb2tuio.local",
        )

    def do_GET(self):
        if not self.valid_host():
            return self.reply(403, {"error": "Откройте панель по имени .local или IP Raspberry Pi."})
        path = urlsplit(self.path).path
        if path in ASSETS:
            name, mime = ASSETS[path]
            return self.respond(200, pkgutil.get_data("usb2tuio", f"web/{name}"), mime)
        if path == "/api/status":
            state = self.server.state
            with state.lock:
                result = {**state.status, "config": state.config, "token": state.token}
            result.update({
                "request_ip": self.client_address[0], "pi_ip": self.connection.getsockname()[0],
                "hostname": HOSTNAME + ".local",
            })
            return self.reply(200, result)
        self.reply(404, {"error": "Страница не найдена."})

    def do_POST(self):
        state = self.server.state
        if not self.valid_host() or not secrets.compare_digest(
            self.headers.get("X-USB2TUIO", "").encode(), state.token.encode()
        ):
            return self.reply(403, {"error": "Обновите страницу и повторите действие."})
        path = urlsplit(self.path).path
        try:
            if path == "/api/config":
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2048:
                    raise ValueError("Некорректный запрос.")
                config = state.save(json.loads(self.rfile.read(length)))
                return self.reply(200, {"config": config})
            if path == "/api/test":
                state.test()
                return self.reply(200, {"ok": True})
        except (ValueError, TimeoutError) as exc:
            return self.reply(400, {"error": str(exc)})
        except OSError:
            logging.exception("Cannot save configuration")
            return self.reply(500, {"error": "Не удалось записать настройки."})
        self.reply(404, {"error": "Страница не найдена."})


def default_config():
    state = os.environ.get("XDG_STATE_HOME")
    root = Path(state) if state else Path.home() / ".local" / "state"
    return root / "usb2tuio" / "config.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    state = State(args.config or default_config())
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with ThreadingHTTPServer((args.listen, args.port), Handler) as http:
        http.state = state
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        logging.info("Panel listening on %s:%s", *http.server_address)
        try:
            Bridge(state).run(stop)
        finally:
            http.shutdown()
            worker.join()


if __name__ == "__main__":
    main()

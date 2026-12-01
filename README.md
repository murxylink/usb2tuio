# USB2TUIO

USB2TUIO sends touches from one USB HID touchscreen as TUIO 1.1 or 2.0 over UDP. The web panel sets the destination, protocol and axis mapping, previews touches and sends a test gesture.

## System requirements

- Linux with USB HID and evdev (`/dev/input/event*`), Python 3.8+, and read access to the touchscreen device.
- One USB host port and an IPv4 network connection to the receiver.
- Expected minimum for a headless setup: 1 CPU core, 256 MiB RAM, and 5 MiB free for USB2TUIO and its settings. The OS and Python use additional storage.

## Install

Download the archive from Releases and run:

```sh
tar -xzf usb2tuio-0.1.0-linux.tar.gz
cd usb2tuio-0.1.0
sudo sh install.sh
```

The installer enables startup on systemd and OpenRC. On other systems, run `usb2tuio` manually. To run directly from the extracted archive, use `python3 usb2tuio.pyz`.

## Configure

1. Connect the touchscreen and open `http://<board-ip>:8080`.
2. Set **Target host** to the receiver's IPv4 address. Match the UDP port and TUIO version on both sides. The defaults are `3333/UDP` and **TUIO 1.1**.
3. Save the settings and send a test gesture. Use the touch preview to check whether **Swap X/Y**, **Flip X** or **Flip Y** is needed.

The service uses the `input` group by default. Pass `--input-group NAME` if the device uses another group. On systemd, use `sudo sh install.sh --port 80` to serve the panel on port 80. The name `usb2tuio.local` works when the board is named `usb2tuio` and mDNS is enabled.

## Build

`python3 tools/build_package.py` writes the archive to `dist/`.

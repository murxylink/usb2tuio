#!/bin/sh
set -eu

usage() {
    cat <<'EOF'
Usage: sudo sh install.sh [--service auto|systemd|openrc|none]
                          [--port 8080] [--input-group input]

Auto selects the running systemd or OpenRC. Otherwise it installs the
usb2tuio command for manual use. Existing application settings are preserved.
EOF
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

service=auto
port=8080
input_group=input
while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --service|--port|--input-group)
            [ "$#" -ge 2 ] || fail "Missing value for $1."
            case "$1" in
                --service) service=$2 ;;
                --port) port=$2 ;;
                --input-group) input_group=$2 ;;
            esac
            shift 2
            ;;
        *) fail "Unknown option: $1. See --help." ;;
    esac
done

case "$service" in
    auto|systemd|openrc|none) ;;
    *) fail "Choose auto, systemd, openrc or none for --service." ;;
esac
case "$port" in
    ''|*[!0-9]*) fail "Use a TCP port from 1 to 65535." ;;
esac
[ "${#port}" -le 5 ] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] ||
    fail "Use a TCP port from 1 to 65535."
case "$input_group" in
    ''|*[!a-zA-Z0-9_.-]*) fail "Invalid input group." ;;
esac

[ "$(id -u)" -eq 0 ] || fail "Run with sudo, or run the .pyz directly without installing."
command -v python3 >/dev/null || fail "Install Python 3.8 or newer using your distribution."
python3 -c 'import sys; sys.exit(sys.platform != "linux" or sys.version_info < (3, 8))' ||
    fail "This installer requires Linux and Python 3.8 or newer."

if [ "$service" = auto ]; then
    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null; then
        service=systemd
    elif [ -f /run/openrc/softlevel ] && command -v rc-service >/dev/null; then
        service=openrc
    else
        service=none
    fi
fi

if [ "$service" != none ]; then
    python3 -c 'import grp, sys; grp.getgrnam(sys.argv[1])' "$input_group" 2>/dev/null ||
        fail "Group '$input_group' does not exist. Use --input-group with the group of the touchscreen event device, or --service none."
fi

bind_capability=
case "$service" in
    systemd)
        command -v systemctl >/dev/null || fail "systemctl is missing."
        if [ "$port" -lt 1024 ]; then
            bind_capability='AmbientCapabilities=CAP_NET_BIND_SERVICE'
        fi
        ;;
    openrc)
        for tool in rc-service rc-update supervise-daemon openrc-run; do
            command -v "$tool" >/dev/null || fail "$tool is missing."
        done
        openrc_run=$(command -v openrc-run)
        unprivileged_start=1024
        if [ -r /proc/sys/net/ipv4/ip_unprivileged_port_start ]; then
            unprivileged_start=$(cat /proc/sys/net/ipv4/ip_unprivileged_port_start)
        fi
        [ "$port" -ge "$unprivileged_start" ] ||
            fail "OpenRC runs USB2TUIO as an unprivileged account. Choose TCP port $unprivileged_start or higher."
        ;;
esac

cd "$(dirname "$0")"
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT

app=usb2tuio.pyz
if [ ! -f "$app" ]; then
    app="$staging/usb2tuio.pyz"
    python3 tools/build_package.py --zipapp "$app"
fi
python3 "$app" --version >/dev/null

if [ "$service" = openrc ]; then
    if ! id usb2tuio >/dev/null 2>&1; then
        nologin=$(command -v nologin || printf '%s' /bin/false)
        if command -v useradd >/dev/null; then
            useradd --system --no-create-home --gid "$input_group" --shell "$nologin" usb2tuio
        elif command -v adduser >/dev/null; then
            adduser -S -D -H -G "$input_group" -s "$nologin" usb2tuio
        else
            fail "useradd or BusyBox adduser is required to create the OpenRC service account."
        fi
    fi
    [ "$(id -u usb2tuio)" -ne 0 ] || fail "The USB2TUIO service account must be unprivileged."
    install -d -m 0700 /var/lib/usb2tuio
    chown usb2tuio /var/lib/usb2tuio
fi

install -d -m 0755 /usr/local/lib/usb2tuio /usr/local/bin
install -m 0644 "$app" /usr/local/lib/usb2tuio/usb2tuio.pyz.new
mv -f /usr/local/lib/usb2tuio/usb2tuio.pyz.new /usr/local/lib/usb2tuio/usb2tuio.pyz
cat > "$staging/usb2tuio" <<'EOF'
#!/bin/sh
exec python3 /usr/local/lib/usb2tuio/usb2tuio.pyz "$@"
EOF
install -m 0755 "$staging/usb2tuio" /usr/local/bin/usb2tuio

case "$service" in
    systemd)
        sed -e "s/@PORT@/$port/g" -e "s/@INPUT_GROUP@/$input_group/g" \
            -e "s/@BIND_CAPABILITY@/$bind_capability/g" services/usb2tuio.service.in > "$staging/usb2tuio.service"
        install -m 0644 "$staging/usb2tuio.service" /etc/systemd/system/usb2tuio.service
        systemctl daemon-reload
        systemctl enable usb2tuio.service
        systemctl restart usb2tuio.service
        ;;
    openrc)
        sed -e "s/@PORT@/$port/g" -e "s/@INPUT_GROUP@/$input_group/g" \
            -e "s|@OPENRC_RUN@|$openrc_run|g" services/usb2tuio.openrc.in > "$staging/init"
        install -m 0755 "$staging/init" /etc/init.d/usb2tuio
        rc-update add usb2tuio default
        if rc-service usb2tuio status >/dev/null 2>&1; then
            rc-service usb2tuio restart
        else
            rc-service usb2tuio start
        fi
        ;;
    none)
        printf 'Run: usb2tuio --port %s\n' "$port"
        exit 0
        ;;
esac
printf 'USB2TUIO panel TCP port: %s\n' "$port"

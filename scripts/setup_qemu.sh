#!/usr/bin/env bash
# Download, install, and build QEMU 8.2.2 with both generated vNPU devices.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QEMU_DIR="$ROOT/../qemu-8.2.2"
QEMU_URL="https://download.qemu.org/qemu-8.2.2.tar.xz"

usage() {
    cat <<'EOF'
Usage: scripts/setup_qemu.sh [--qemu-dir DIR]

Download QEMU 8.2.2 when needed, install the generated vNPU devices,
configure an x86_64-softmmu build, compile it, and verify both devices.

  --qemu-dir DIR  QEMU source tree (default: ../qemu-8.2.2)
  -h, --help      show this help
EOF
}

die() {
    echo "error: $*" >&2
    exit 1
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --qemu-dir)
            [ "$#" -ge 2 ] || die "--qemu-dir needs a path"
            QEMU_DIR="$2"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

cd "$ROOT"

missing=()
for tool in python3 ninja tar; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
done

if command -v cc >/dev/null 2>&1; then
    :
elif command -v gcc >/dev/null 2>&1; then
    :
elif command -v clang >/dev/null 2>&1; then
    :
else
    missing+=("C compiler")
fi

if command -v curl >/dev/null 2>&1; then
    DOWNLOADER=curl
elif command -v wget >/dev/null 2>&1; then
    DOWNLOADER=wget
else
    DOWNLOADER=
    missing+=("curl or wget")
fi

if [ "${#missing[@]}" -ne 0 ]; then
    printf 'error: missing required tools: %s\n' "${missing[*]}" >&2
    cat >&2 <<'EOF'
On Debian/Ubuntu, install the build prerequisites with:
  sudo apt-get update
  sudo apt-get install build-essential curl ninja-build tar xz-utils \
    libglib2.0-dev libpixman-1-dev pkg-config python3 python3-venv
EOF
    exit 1
fi

if [ ! -d "$QEMU_DIR" ]; then
    parent="$(dirname "$QEMU_DIR")"
    mkdir -p "$parent"
    archive="$(mktemp "$parent/.qemu-8.2.2.XXXXXX.tar.xz")"
    staging="$(mktemp -d "$parent/.qemu-8.2.2.extract.XXXXXX")"
    cleanup() {
        rm -f "$archive"
        rm -rf "$staging"
    }
    trap cleanup EXIT

    echo "Downloading QEMU 8.2.2..."
    if [ "$DOWNLOADER" = curl ]; then
        curl -fL "$QEMU_URL" -o "$archive"
    else
        wget -O "$archive" "$QEMU_URL"
    fi
    tar -tf "$archive" >/dev/null || die "download is not a readable tar archive"
    tar -xf "$archive" -C "$staging"
    [ -d "$staging/qemu-8.2.2" ] \
        || die "archive does not contain the qemu-8.2.2 source tree"
    mv "$staging/qemu-8.2.2" "$QEMU_DIR"
    cleanup
    trap - EXIT
fi

python3 tools/gen_vchip.py install-qemu --qemu-dir "$QEMU_DIR"
mkdir -p "$QEMU_DIR/build"
if [ ! -f "$QEMU_DIR/build/build.ninja" ]; then
    (cd "$QEMU_DIR/build" && ../configure --target-list=x86_64-softmmu)
fi
ninja -C "$QEMU_DIR/build" qemu-system-x86_64

QEMU_BIN="$QEMU_DIR/build/qemu-system-x86_64"
[ -x "$QEMU_BIN" ] || die "QEMU build did not produce $QEMU_BIN"
devices="$("$QEMU_BIN" -device help 2>&1 | grep vnpu)" \
    || die "QEMU device list contains no vNPU devices"
printf '%s\n' "$devices"
printf '%s\n' "$devices" | grep -q 'vnpu-pci' \
    || die "QEMU device list is missing vnpu-pci"
printf '%s\n' "$devices" | grep -q 'vnpu-tiny-mlp' \
    || die "QEMU device list is missing vnpu-tiny-mlp"
echo "QEMU vNPU device check passed."

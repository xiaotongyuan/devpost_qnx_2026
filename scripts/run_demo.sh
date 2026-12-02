#!/usr/bin/env bash
# Run the QNX-vNPU-Gen demo flow. Every line of output comes from a real command.
#
# Default (no QEMU, no QNX needed):
#   [1] validate both chips (spec + recipe)   [2] generate --check   [3] L1 tests
# Optional slower layers:
#   --l2    L2 qtest against both generated QEMU devices (needs the custom QEMU build)
#   --qnx   L3: build the IFS and boot QNX with both devices (needs QNX SDP + QEMU)
#
# The default run does not modify chip specs or recipes. L1 tests may rewrite generated
# outputs with identical content. --qnx also rebuilds ignored artifacts in qnx/image
# and qnx/lib.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUN_L2=0
RUN_QNX=0
QEMU_BIN="${QEMU:-$ROOT/../qemu-8.2.2/build/qemu-system-x86_64}"
SDP_DIR="${QNX_SDP:-$ROOT/../qnxsdp-8.0.6}"
SPECS=(chips/h20_lite/spec.json chips/tiny_mlp/spec.json)

usage() {
    cat <<'EOF'
Usage: scripts/run_demo.sh [options]

  (no options)   validate both chips, generate --check, L1 tests
  --l2           also run L2 qtest (needs QEMU with vnpu-pci and vnpu-tiny-mlp)
  --qnx          also run L3 on QNX and print the key guest markers
                 (needs a QNX SDP 8.0 you are licensed to use, and QEMU)
  --all          same as --l2 --qnx
  --qemu PATH    qemu-system-x86_64 to use (default: ../qemu-8.2.2/build/qemu-system-x86_64,
                 or $QEMU)
  --sdp PATH     QNX SDP root (default: ../qnxsdp-8.0.6, or $QNX_SDP)
  -h, --help     show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --l2) RUN_L2=1 ;;
        --qnx) RUN_QNX=1 ;;
        --all) RUN_L2=1; RUN_QNX=1 ;;
        --qemu) [ $# -ge 2 ] || { echo "error: --qemu needs a path" >&2; exit 2; }
                QEMU_BIN="$2"; shift ;;
        --sdp)  [ $# -ge 2 ] || { echo "error: --sdp needs a path" >&2; exit 2; }
                SDP_DIR="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "error: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

die() { echo "error: $*" >&2; exit 1; }

section() { printf '\n==== %s ====\n' "$*"; }

TMP_LOG="$(mktemp)"
trap 'rm -f "$TMP_LOG"' EXIT

# Run a command, show only its summary lines on success, show everything on failure.
run_summarized() {
    local label="$1"; shift
    if "$@" >"$TMP_LOG" 2>&1; then
        grep -E '^(Ran [0-9]+ tests?|OK|\[OK\]|\[SUCCESS\])' "$TMP_LOG" || true
        echo "PASS  $label"
    else
        cat "$TMP_LOG"
        die "FAILED: $label"
    fi
}

# ---- dependency checks (before any work) -----------------------------------
command -v python3 >/dev/null 2>&1 || die "python3 not found"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "Python 3.10 or newer is required"
command -v gcc >/dev/null 2>&1 \
    || die "gcc not found (an L1 test compiles the libvnpu host checks)"

if [ "$RUN_L2" = 1 ] || [ "$RUN_QNX" = 1 ]; then
    [ -x "$QEMU_BIN" ] || die "QEMU not found or not executable: $QEMU_BIN
       build it with: python3 tools/gen_vchip.py install-qemu --qemu-dir <qemu-src>
       then: ninja -C <qemu-src>/build qemu-system-x86_64   (or pass --qemu PATH)"
    DEVICES="$("$QEMU_BIN" -device help 2>&1 || true)"
    for dev in vnpu-pci vnpu-tiny-mlp; do
        printf '%s\n' "$DEVICES" | grep -q "name \"$dev\"" \
            || die "QEMU at $QEMU_BIN does not contain device '$dev' (re-run install-qemu and rebuild)"
    done
    export QEMU="$QEMU_BIN"
fi

if [ "$RUN_QNX" = 1 ]; then
    [ -d "$SDP_DIR" ] || die "QNX SDP not found: $SDP_DIR
       The SDP is proprietary and is not part of this repository.
       Install it yourself and pass --sdp PATH (or set QNX_SDP)."
    [ -f "$SDP_DIR/qnxsdp-env.sh" ] || die "$SDP_DIR does not look like a QNX SDP (no qnxsdp-env.sh)"
    export QNX_SDP="$SDP_DIR"
fi

echo "QNX-vNPU-Gen demo  (repo: $(basename "$ROOT"))"
echo "layers: L1 always, L2 $([ "$RUN_L2" = 1 ] && echo on || echo off), L3 $([ "$RUN_QNX" = 1 ] && echo on || echo off)"

# ---- [1] validate both inputs ----------------------------------------------
section "[1] VALIDATE two user inputs: chip spec + recipe, for two chips"
for spec in "${SPECS[@]}"; do
    [ -f "$spec" ] || die "missing $spec"
    python3 tools/gen_vchip.py validate --spec "$spec" || die "validate failed for $spec"
done

# ---- [2] generated outputs are current -------------------------------------
section "[2] GENERATE --check: QEMU device + QNX backend + manifest are current"
for spec in "${SPECS[@]}"; do
    python3 tools/gen_vchip.py generate --spec "$spec" --check \
        || die "generated outputs are stale for $spec (run: python3 tools/gen_vchip.py generate --spec $spec)"
done
python3 - <<'EOF'
import json
for chip in ("h20_lite", "tiny_mlp"):
    m = json.load(open(f"chips/{chip}/generated/manifest.json", encoding="utf-8"))
    print(f"{chip:9} node={m['device']['device_node']:15} "
          f"qemu={m['device']['qemu_device_name']}")
    print(f"          hardware_contract_id={m['hardware_contract_id'][:16]}...")
    print(f"          recipe_profile_id   ={m['recipe_profile_id'][:16]}...")
    print(f"          combined_backend_id ={m['combined_backend_id'][:16]}...")
EOF

# ---- [3] L1 -----------------------------------------------------------------
section "[3] L1 generator tests (no QEMU, no QNX)"
run_summarized "L1 golden headers" python3 tests/generator/test_headers.py
run_summarized "L1 schema, recipe, backend, IDs" python3 tests/generator/test_schema.py

# ---- [4] L2 -----------------------------------------------------------------
if [ "$RUN_L2" = 1 ]; then
    section "[4] L2 qtest: generated QEMU devices, no guest OS"
    run_summarized "L2 h20_lite (vnpu-pci)" python3 tests/vchip/test_vnpu.py
    run_summarized "L2 tiny_mlp (vnpu-tiny-mlp)" python3 tests/vchip/test_tiny_mlp.py
else
    echo
    echo "(L2 not run: add --l2 once the custom QEMU is built)"
fi

# ---- [5] L3 -----------------------------------------------------------------
if [ "$RUN_QNX" = 1 ]; then
    section "[5] L3 QNX guest: boot both devices, run the same generic client"
    if python3 tests/qnx/test_l3.py --print-markers >"$TMP_LOG" 2>&1; then
        sed -n '/===== QNX guest key markers =====/,/===== end of markers =====/p' "$TMP_LOG"
        grep -E '^(Ran [0-9]+ tests?|OK)' "$TMP_LOG" || true
        # Confirm the evidence is really in the output (a skipped class also exits 0).
        fail=0
        expect() {  # expect <count> <fixed string>
            local got
            got="$(grep -cF -- "$2" "$TMP_LOG" || true)"
            if [ "$got" -ne "$1" ]; then
                echo "error: expected $1 x '$2' in guest output, found $got" >&2; fail=1
            fi
        }
        expect 2 "PROBE PASS"
        expect 2 "INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10"
        expect 2 "SHUTDOWN PASS"
        expect 1 "vnpu-h20: MSI vector="
        expect 1 "vnpu-tiny-mlp: completion poll"
        [ "$fail" = 0 ] || die "L3 finished without the expected guest markers (was it skipped?)"
        echo "PASS  L3 QNX guest"
    else
        cat "$TMP_LOG"
        die "FAILED: L3 QNX guest"
    fi
else
    echo
    echo "(L3 not run: add --qnx with a QNX SDP and QEMU; see tutorial/CODELAB.md)"
fi

section "DONE"
echo "Layers run: L1$([ "$RUN_L2" = 1 ] && echo ', L2')$([ "$RUN_QNX" = 1 ] && echo ', L3')"
echo "This is a software-model flow. It does not verify RTL or real silicon."

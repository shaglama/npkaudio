#!/usr/bin/env bash
# scripts/ci.sh [--part K/N]
#
# Every gate of npkaudio: the Phase-0 seeds, the proof gate, and one suite for each work package. What a suite checks is
# written at its top. --part 2/4 runs every fourth step, beginning with the second: several machines share the work.
#
# The other libraries have to be checked out next to this repository. NIKOS is needed too: where it is not installed, as on hosted
# runners, NPKAUDIO_ALLOW_NO_NIKOS=1 leaves the proofs out and says so; everything else runs.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

part=1 parts=1
if (( $# > 0 )); then
    [[ $# == 2 && "$1" == --part && "$2" =~ ^([1-9])/([1-9])$ ]] && (( BASH_REMATCH[1] <= BASH_REMATCH[2] )) || {
        echo "usage: scripts/ci.sh [--part K/N]" >&2
        exit 2
    }
    part="${BASH_REMATCH[1]}" parts="${BASH_REMATCH[2]}"
fi

for sibling in alternative-intelligence-cp/nitpick shaglama/npkbus; do
    [[ -d "../${sibling#*/}" ]] || {
        echo "[ci] FAIL: ../${sibling#*/} is missing: git clone https://github.com/$sibling next to this repository" >&2
        exit 1
    }
done

has_nikos=0
if command -v "${IKOS_PP:-ikos-pp}" >/dev/null 2>&1 && command -v "${IKOS_ANALYZER:-ikos-analyzer}" >/dev/null 2>&1; then
    has_nikos=1
elif [[ "${NPKAUDIO_ALLOW_NO_NIKOS:-0}" != "1" ]]; then
    echo "[ci] FAIL: ikos-pp / ikos-analyzer not found (set NPKAUDIO_ALLOW_NO_NIKOS=1 to do without the proofs)" >&2
    exit 1
fi

count=0 ran=0
step() { # label, command...
    count=$((count + 1))
    (( (count - 1) % parts == part - 1 )) || return 0
    echo "=== [$count] $1 ==="
    shift
    "$@"
    ran=$((ran + 1))
}

if (( has_nikos )); then
    step "Phase-0 seeds (AT-AUD-21)" bash scripts/verify_seed.sh --require-nikos
    step "the proof gate finds planted faults" python3 -B tests/nikos_gate.py
else
    step "Phase-0 seeds, without NIKOS" bash scripts/verify_seed.sh
fi
step "WP-19 Opus next to libopus, and its conformance vectors (AT-AUD-17, 18)" python3 -B tests/wp19_opus.py
step "WP-23 the mixer next to a model (AT-AUD-06, 10, 19, 22)" python3 -B tests/wp23_mixer.py
step "WP-20 Ogg files (AT-AUD-16, 18)" python3 -B tests/wp20_ogg.py
step "WP-24 with PipeWire (AT-AUD-03, 04, 08, 20)" python3 -B tests/wp24_live.py
step "WP-17 FLAC (AT-AUD-13, 14, 15, 18)" python3 -B tests/wp17_flac.py
step "WP-16 WAV (AT-AUD-12, 18)" python3 -B tests/wp16_wav.py
step "WP-11 filters, rates and the limiter (AT-AUD-09, 10, 11)" python3 -B tests/wp11_dsp.py
step "WP-08 ALSA with a card that isn't there (AT-AUD-05, 07)" python3 -B tests/wp08_alsa.py
step "WP-01 what threads share (AT-AUD-01, 02, 03, 06)" python3 -B tests/wp01_shared.py
step "WP-26 proofs, and no floating point (AT-AUD-21)" python3 -B tests/wp26_proofs.py
step "WP-27 what sound costs, and the earcons (AT-AUD-20, 22)" python3 -B tests/wp27_bench.py
step "WP-28 the program of the README" python3 -B tests/wp28_readme.py
step "the cards of a real kernel, in a virtual machine (AT-AUD-05, 08)" python3 -B tests/vm_cards.py
step "the blueprint and the code agree" python3 -B tests/check_npkaudio_plan.py

echo "[ci] $ran of $count steps passed (part $part/$parts)$( (( has_nikos )) || echo ', without the proofs')"

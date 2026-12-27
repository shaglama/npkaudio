Model: Neon
Date: 2026-12-27

# `shaglama/npkaudio` Phase-0 Bootstrap Checklist

- **Upstream Repository**: `https://github.com/shaglama/npkaudio` (skeleton commit `ee13f391ae38df9947c4ae01350300885b836189`)
- **Ecosystem Build Tier**: `Tier 2` (Linux-only)
- **Scope**: `28` Work Packages | `12` Frozen Interface Ports | `22` Acceptance Gates

## Included Blueprints
- `research/NPKAUDIO-MASTER-BLUEPRINT.md`

## Phase-0 Seeds

Each seed compiles with `npkc --extra-picky=no-wildx`, links and exits `0` at `-O0` and `-O2`. A NIKOS pass covers the calls the seed's harness makes with its fixed arguments; it does not cover every input or Nitpick's own traps (`IntOverflow`, `ShiftRange`, ...). See the header of `scripts/verify_seed.sh`.

- `src/seed/npkaudio_seed.npk`: NIKOS `0` errors, `0` warnings (`48` checks: `48` `Ok`, `0` `Unreachable`)

## Quick Verification Command
```bash
./scripts/verify_seed.sh                  # skips NIKOS, out loud, when it is not installed
./scripts/verify_seed.sh --require-nikos  # CI and before landing
```

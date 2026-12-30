# npkaudio

An audio library for the [npkgui](https://github.com/shaglama/npkgui) stack, in [Nitpick](https://github.com/alternative-intelligence-cp/nitpick), without C libraries. It will play and mix sound on Linux, and give video its clock.

**Planned.** Nothing here can be used yet. The [execution order](https://github.com/shaglama/npkgui/blob/main/roadmap/EXECUTION-ORDER.md) shows what comes before it.

## What it will do

- Mixing, resampling and effects that never allocate or wait on the audio thread.
- Decoders for WAV, FLAC and Opus, made for untrusted files.
- Output to the sound servers and devices of Linux, without their C libraries in the process.
- A clock counted from the samples that the hardware has played.

[npkvideo](https://github.com/shaglama/npkvideo) keeps its pictures in step with this clock, and [npkgui](https://github.com/shaglama/npkgui) plays its cues.

## What's here

| | |
|---|---|
| [Blueprint](research/NPKAUDIO-MASTER-BLUEPRINT.md) | The design, the interfaces that others rely on, the work packages and their acceptance tests |
| [Phase 0](roadmap/PHASE0-CHECKLIST.md) | Where to begin |
| `src/seed` | Small programs that pin down the riskiest arithmetic of the plan |

`scripts/verify_seed.sh` builds the seed with `npkc`, runs it at `-O0` and `-O2`, and has NIKOS check it where that is installed. It
needs Linux on x86-64 and LLVM 20.1.8.

## License

Apache-2.0. See [LICENSE](LICENSE).

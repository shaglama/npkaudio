Model: Neon
Date: 2026-12-27
Project: `npkaudio` (Linux-Native Real-Time PipeWire / Direct-ALSA Audio Engine, Wait-Free Fixed/SIMD DSP Graph & Pure-Nitpick WAV/FLAC/Ogg-Opus Codec Suite)
Target Repository: `https://github.com/shaglama/npkaudio` (initial commit `ee13f391ae38df9947c4ae01350300885b836189`, `Apache-2.0`)
Platform Scope: **100% Linux-Focused** (Zero Windows WASAPI or macOS CoreAudio shims; `D-149` `NPKDRV03` PipeWire `nbridge::Shm` companion + zero-C Linux Kernel ALSA PCM `/dev/snd/pcmC*D*` `ioctl` failover + headless offline render sink)
Companion Repositories: `npkvideo` (`bcd6a8d`), `npkcompress` (`e934f11`), `npkbus` (`b0e6b5c`), `npkgui` (`80aed38`)
Mandate: `safety > correctness > performance > all else` (`100% --extra-picky=no-wildx`, zero in-process C audio libraries, zero RT-thread allocations/locks/syscalls/subnormals, `RFC 9639` FLAC + `RFC 6716`/`7845` Ogg-Opus + RF64 WAV, Z3/`npkprove` + NIKOS `SAFE`)

# `npkaudio` Master Architecture & Parallel Implementation Blueprint

## 1. Executive Mandate & Linux-Native Dual-Backend Audio Architecture

**`shaglama/npkaudio`** (`NPKAudio -- Audio library in Nitpick`, initial commit `ee13f391ae38df9947c4ae01350300885b836189`) is Nitpick's **Linux-native, hard-real-time audio playback, capture, mixing, DSP, and lossless/low-latency codec foundation**. It powers UI sound cues, accessibility screen-reader cues, game/editor spatial audio (`noom`), real-time synthesis, and the **hardware-consumed master sample clock** to which `npkvideo` (`PORT-VID-11`) locks lip-sync within the **ATSC IS-191 `[-15 ms, +45 ms]`** window (`video_pts - audio_clock`: sound leads by at most `15 ms`, lags by at most `45 ms`).

Linking `libpipewire-0.3`, `libpulse`, `libasound` (`alsa-lib`), `libsndfile`, `libFLAC`, or `libvorbis` directly into a Nitpick process violates **`D-149`** and imports two distinct failure modes:
1. **Codec & Transport Memory-Safety CVEs**: 32-bit sample/block multiplication overflows (`libsndfile` **`CVE-2026-37555`**), negative lap-count stack overflows (`libvorbis` **`CVE-2026-137079`**), encoder heap leaks (`libFLAC` **`CVE-2026-137081`**), PipeWire Pulse-layer sandbox escapes (**`CVE-2026-5674`**), and kernel stack infoleaks through an uninitialized audio timestamp (Linux ALSA **`CVE-2026-157456`**, Dec 22, 2026).
2. **PipeWire Transport `memfd` ABI Drift**: While PipeWire's Unix domain socket wire framing (`16`-byte message header + `8`-byte-aligned `SPA_POD`, [docs.pipewire.org/page_native_protocol.html](https://docs.pipewire.org/page_native_protocol.html)) is documented, PipeWire 1.6.12 explicitly documents that **`struct pw_node_activation` inside the shared real-time transport `memfd` is internal and NOT ABI-stable across PipeWire minor updates**. Any pure-socket client that hardcodes `pw_node_activation` struct offsets risks silent memory corruption or broken quantum wakeups whenever a Linux distribution updates PipeWire!

`npkaudio` solves both problems cleanly with a **Three-Tier Linux-Only Architecture**:

1. **Tier 1 (Desktop Linux Default — `npkpw_drv` PipeWire Companion via `D-149` `NPKDRV03` + `nbridge::Shm` + `eventfd`)**:
   - A tiny, audited `< 750`-LOC `C11` helper (`driver/npkpw_drv.c`, `seccomp-bpf` jailed, zero network sockets, `F_ADD_SEALS` sealed `memfd`) links `libpipewire-0.3` out-of-process so PipeWire's own library handles `pw_node_activation` across any distro PipeWire version (`1.0..1.6.12+`). `spawn_driver` starts it with an empty environment, so `XDG_RUNTIME_DIR` (and `PIPEWIRE_REMOTE` if set) crosses the wire in the `NPKDRV03` handshake and the helper applies it with `setenv` before `pw_init`; without it the PipeWire socket cannot be found.
   - Between `npkaudio` (pure Nitpick) and `npkpw_drv`, the ABI is **100% frozen and Nitpick-owned**: a wait-free single-producer/single-consumer (`SPSC`) PCM frame ring (`float32` / `int32` planar or interleaved) + atomic `AudioClockPage` (`written_frames`, `hw_delay_frames`, `quantum_frames`, `rate_hz`, `xrun_count`) in `nbridge::Shm`, triggered per quantum by a single `eventfd` descriptor passed over `NPKDRV03` `SCM_RIGHTS`!
2. **Tier 2 (Zero-C Direct Linux Kernel ALSA PCM `/dev/snd/pcmC*D*p|c` `ioctl` Backend + Live `D-149` Failover)**:
   - On embedded Linux appliances, headless workstations, kiosks without PipeWire, or within **one quantum (`<= 5.3 ms`)** if `npkpw_drv` ever faults or PipeWire restarts, `npkaudio` speaks directly to the Linux kernel's stable `/usr/include/sound/asound.h` UAPI via raw `sys(SYS_ioctl, ...)` and `sys(SYS_mmap, ...)` (`0` `libasound.so` C dependency!).
3. **Tier 3 (Deterministic Null / Offline Render Sink)**:
   - Cycle-exact virtual quantum clock for headless CI, `npkvideo` A/V sync regression tests, and faster-than-realtime golden WAV/FLAC export.

## 2. Verified Linux ALSA PCM UAPI Constants & Six Audio CVEs

### 2.1 LP64-Verified Linux Kernel ALSA PCM `ioctl` ABI (`/usr/include/sound/asound.h`)

All constants and struct offsets were verified by compiling and running a C program against `<sound/asound.h>` on x86_64 Linux LP64 (`field=N` in the last column is the field's byte offset):

| ALSA `ioctl` Symbol | LP64 Struct Size | Exact Request Hex | Nitpick `int64` Decimal | Exact Role in `npkaudio` Tier-2 Kernel Backend |
| :--- | :---: | :---: | :---: | :--- |
| `SNDRV_PCM_IOCTL_PVERSION` | `4` B | `0x80044100` | `2147762432` | Verify kernel ALSA PCM ABI `>= 2.0.15` on `/dev/snd/pcmC*D*p\|c`. |
| `SNDRV_PCM_IOCTL_INFO` | `288` B | `0x81204101` | `2166374657` | Query card/device ID, stream direction, and subdevice count. |
| `SNDRV_PCM_IOCTL_TTSTAMP` | `4` B | `0x40044103` | `1074020611` | Select the clock behind `tstamp`: `SNDRV_PCM_TSTAMP_TYPE_MONOTONIC` (`1`, `CLOCK_MONOTONIC`). |
| `SNDRV_PCM_IOCTL_HW_REFINE` | `608` B | `0xC2604110` | `3261088016` | Refine hardware masks/intervals (`ACCESS`, `FORMAT`, `CHANNELS`, `RATE`, `PERIOD_SIZE`, `BUFFER_SIZE`). |
| `SNDRV_PCM_IOCTL_HW_PARAMS` | `608` B | `0xC2604111` | `3261088017` | Commit hardware ring parameters (`flags=0`, `masks=4`, `intervals=260`, `rmask=512`, `cmask=516`, `info=520`, `msbits=524`, `rate_num=528`, `rate_den=532`, `fifo_size=536`). |
| `SNDRV_PCM_IOCTL_SW_PARAMS` | `136` B | `0xC0884113` | `3230155027` | Configure `tstamp_mode=0`, `period_step=4`, `avail_min=16`, `start_threshold=32`, `stop_threshold=40`, `silence_threshold=48`, `boundary=64`. |
| `SNDRV_PCM_IOCTL_STATUS` | `152` B | `0x80984120` | `2157461792` | Read `state=0`, `tstamp=24`, `appl_ptr=40`, `hw_ptr=48`, `delay=56`, `avail=64` from a zeroed buffer; `audio_tstamp_data=92` and `audio_tstamp=96` are never read (`CVE-2026-157456`). |
| `SNDRV_PCM_IOCTL_HWSYNC` | `0` B | `0x00004122` | `16674` | Force hardware pointer resynchronization after recovery. |
| `SNDRV_PCM_IOCTL_SYNC_PTR` | `136` B | `0xC0884123` | `3230155043` | Coherent fallback when `STATUS` (`0x80000000`) / `CONTROL` (`0x81000000`) `mmap` is unsupported (`-ENXIO`). |
| `SNDRV_PCM_IOCTL_PREPARE` | `0` B | `0x00004140` | `16704` | Arm configured PCM stream and recover cleanly from `-EPIPE` XRUNs. |
| `SNDRV_PCM_IOCTL_START` / `DROP` / `DRAIN` | `0` B | `0x00004142..44` | `16706..16708` | Start playback/capture, immediate stop (`DROP`), or clean tail drain (`DRAIN`). |
| `SNDRV_PCM_IOCTL_WRITEI_FRAMES` | `24` B | `0x40184150` | `1075331408` | Fallback interleaved frame write (`struct snd_xferi { s64 result; void *buf; u64 frames; }`) when `DATA` (`0x00000000`) `mmap` is unavailable. |
| `SNDRV_PCM_IOCTL_READI_FRAMES` | `24` B | `0x80184151` | `2149073233` | Fallback interleaved capture frame read (`struct snd_xferi`). |

### 2.2 Six Audio Transport & Codec CVEs and How `npkaudio` Handles Them

| CVE / Hazard | Affected Component | Root Cause | What `npkaudio` Does About It |
| :--- | :--- | :--- | :--- |
| **`CVE-2026-157456`** *(Dec 22, 2026)* | Linux Kernel ALSA PCM (`snd_pcm_update_hw_ptr0`) | A stream whose audio-timestamp type is `SNDRV_PCM_AUDIO_TSTAMP_TYPE_DEFAULT` (`1`) never gets the driver's `get_time_info()` call, yet `update_audio_tstamp()` copies the unwritten stack variable `audio_tstamp` into the status user space reads ([CVE.org](https://www.cve.org/CVERecord?id=CVE-2026-157456)). | Only the kernel can fix the leak (`6.1.196`, `6.6.166`, `6.12.123`, `6.18.69`, `7.3.10`, `7.4`). A request type is no defense: plain `STATUS` always requests `COMPAT` (`0`), which the kernel turns into `DEFAULT` on hardware without a wall clock. `linux_alsa_pcm.npk` therefore never reads, logs, or forwards `audio_tstamp`; the master clock uses `hw_ptr`, `delay`, and `tstamp`, whose clock `TTSTAMP` sets to `CLOCK_MONOTONIC`. With `tstamp_mode = SNDRV_PCM_TSTAMP_NONE` (`0`) the kernel never enters the path at all. |
| **`CVE-2026-98314`** *(2026)* | Linux Kernel ALSA (`snd_pcm_timer_init()`) | The PCM timer is registered before `timer->private_data` is set, so a concurrent `/proc/asound/timers` read or `snd_timer_open()` + `snd_timer_start()` dereferences `NULL` ([CVE.org](https://www.cve.org/CVERecord?id=CVE-2026-98314)). | User space cannot defend against this; it needs a fixed kernel (`5.10.271`, `5.15.222`, `6.1.189`, `6.6.158`, `6.12.112`, `6.18.54`, `7.2.8`, `7.3`). `npkaudio` opens only `controlC*` and `pcmC*D*` nodes, never `/dev/snd/timer` or `/proc/asound/timers`, so it does not trigger the race itself. |
| **`CVE-2026-5674`** *(Jul 2026, CVSS 8.8)* | PipeWire `<= 1.6.8` (PulseAudio compatibility layer) | A sandboxed (Flatpak) client loads a malicious library through the Pulse layer and escapes the sandbox ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-5674)). | `npkpw_drv` speaks only the native protocol, never loads Pulse modules, runs in an unprivileged `NPKDRV03` sandbox, never sets `pipewire.*` access properties, and passes strictly sanitized ASCII app/stream names. |
| **`CVE-2026-37555`** *(2026)* | `libsndfile 1.2.2` (WAV IMA-ADPCM codec) | 32-bit `samplesperblock * blocks` integer overflow under-allocates PCM buffer -> heap OOB ([SentinelOne](https://www.sentinelone.com/vulnerability-database/cve-2026-37555/)). | `validate_wav_pcm_budget` computes `num_blocks * samples_per_block * channels * bytes_per_sample` in checked 64-bit `int64` capped by `AudioLimits.max_pcm_bytes`! |
| **`CVE-2026-137081`** *(2026)* | `libFLAC 1.5.0` | `FLAC__stream_encoder_finish()` never releases the main thread task's frame bit-writer buffer, so a reused encoder leaks at least `32 KiB` per stream ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-137081)). | Pure-Nitpick `FlacFixedEncoder` and `FlacDecoder` own no heap buffers: both work in a caller-supplied bounded `Arena` / scratch ring that is reset with the stream. |
| **`CVE-2026-137079`** *(2026)* | `libvorbis <= 1.3.7` | `_ov_getlap()` passes a negative sample count from `vorbis_synthesis_lapout()` to `memcpy()`, overflowing the stack ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-137079)). | Zero `libvorbis` C code; all window sizes, LPC orders (`1..32`), and Rice partition orders (`0..15`) are bounds-checked Nitpick integers. |
| **IEEE-754 Subnormal RT Stalls** | Naive float32 audio mixers & IIR reverbs | Exponential decay (`y[n] = a * y[n-1]`) enters `10^-38..10^-45` subnormals -> `50x–100x` x86 microcode traps & XRUN glitches ([VectorDSP](https://vector-dsp.com/blog/what-is-denormal-numbers-audio/)). | Primary `Q2.30` signed fixed-point mixer/biquad core (`0` floats!) + mandatory `MXCSR \|= 0x8040` (`FTZ \| DAZ`) + `NaN`/`Inf` clamp on the `simd<float32, 4>` path! |

## 3. Real-Time DSP, Lock-Free RT Threading & Pure-Nitpick Codec Guarantees

### 3.1 The Four Iron Laws of `npkaudio`'s Real-Time Quantum Callback

Every function callable from the real-time audio quantum thread (`src/rt/*`, `src/dsp/*`) obeys four static invariants enforced by `--extra-picky=no-wildx` and audited in CI (`AT-AUD-06`):
1. **Zero Heap Allocations or Deallocations**: All voice slots (`64` default, configurable at graph creation), delay lines, polyphase FIR tables, and scratch planar buffers are pre-allocated at `AudioEngine::create()`. Retired sound buffers travel back to a non-RT janitor ring via `SpscRetireQueue` before freeing.
2. **Zero Mutexes, Futexes, or Blocking Syscalls**: UI/application threads enqueue `AudioCmd` packets (`PlayBuffer`, `StopVoice`, `SetGainRamp`, `SetPan`, `SetBiquad`, `SeekStream`) over a wait-free power-of-two `SpscCmdRing` using acquire/release atomic indices (`write_head - read_tail <= cap`).
3. **Zero Subnormals & Zero Unclamped `NaN`/`Inf`**:
   - **`Q2.30` Fixed-Point Core (`src/dsp/fixed_q30_biquad.npk`)**: Represents `[-2.0, +2.0)` in `int32` (`1.0 == 1073741824i32`) with `int64` multiply-accumulate (`(a_q30 * x_q30 + 536870912i64) >> 30`), giving `> 180 dB` internal dynamic range, bit-exact determinism across x86_64 and ARM64 Linux, and zero IEEE-754 subnormal traps! `Q2.30` holds samples and the normalized `a1`/`a2` (`|a1| < 2`, `|a2| < 1`, saturated after rounding) but not the numerator of a boosting filter: RBJ peaking/shelf `b` coefficients reach `2 * 10^(dB/20)` (`31.7` at `+24 dB`). `b0..b2` are therefore `Q6.26` `int32` (`(b_q26 * x_q30 + 33554432i64) >> 26`) with boost capped at `+24 dB`; filter state stays `int64`, and only the output is saturated to `int32`.
   - **`simd<float32, 4>` Fast Path (`src/dsp/simd_mixer_limiter.npk`)**: Enables hardware `FTZ | DAZ` (`MXCSR 0x8040`) upon RT thread startup, adds a `1e-25` DC anti-denormal guard for portable fallback, scrubs non-finite inputs (`(bits & 0x7F800000) == 0x7F800000 -> 0.0f`), and finishes with a 64-sample lookahead soft true-peak limiter (`[-1.0, +1.0]`, peaks measured on a `4x` oversampled copy per ITU-R BS.1770 Annex 2).
4. **Synchronous Polyphase + Fractional Sample-Rate Conversion (`src/dsp/resampler_polyphase.npk`)**:
   - Exact `147 : 160` (`44,100 Hz -> 48,000 Hz`) and `160 : 147` (`48,000 Hz -> 44,100 Hz`) windowed-sinc Kaiser (`beta = 10.1`, `~100 dB` stopband attenuation by `beta = 0.1102 * (A - 8.7)`; `8.5` gives only `86 dB`) polyphase FIR tables, plus 4-point Catmull-Rom / Hermite fractional interpolation (`Q16.16` phase accumulator) for dynamic pitch-shifting and subtle A/V clock drift micro-trimming (`+-500 ppm`).

### 3.2 Pure-Nitpick Sans-I/O Codecs (`WAV/RF64`, `FLAC RFC 9639`, `Ogg-Opus RFC 6716/7845`)

- **WAV & RF64 (`src/codecs/wav_rf64.npk`)**: Parses standard `RIFF`/`WAVE` and >4 GiB `RF64`/`ds64` headers, `WAVE_FORMAT_PCM` (`0x0001`, 8/16/24/32-bit), `WAVE_FORMAT_IEEE_FLOAT` (`0x0003`, 32/64-bit with non-finite scrubbing), `WAVE_FORMAT_IMA_ADPCM` (`0x0011`, checked 64-bit block budget defeating `CVE-2026-37555`), and `WAVE_FORMAT_EXTENSIBLE` (`0xFFFE` channel masks & subformat GUIDs), plus lossless WAV/RF64 writer. `validate_wav_pcm_budget` covers one decoded in-memory buffer (`<= 2 GiB`, output samples `<= 4` bytes, so 64-bit float is narrowed to 32-bit); longer `RF64` files are streamed block by block.
- **FLAC `RFC 9639` (`src/codecs/flac_rfc9639.npk`, published December 2024 — [RFC 9639](https://www.rfc-editor.org/info/rfc9639/))**:
  - Validates `"fLaC"` (`0x664C6143`), mandatory `STREAMINFO` (`34` bytes: min/max block size `16..65535`, sample rate `1..1048575 Hz`, `1..8` channels, `4..32` bits/sample, 36-bit total sample count, MD5 signature), `SEEKTABLE`, and `VORBIS_COMMENT`.
  - Decodes every frame in pure Nitpick: 15-bit sync `0b111111111111100` + blocking strategy bit (first two bytes `0xFFF8` fixed / `0xFFF9` variable; `0x3FFE` is the first 14 bits, the 15th is `0`), UTF-8-style coded frame/sample index (up to 7 bytes / 36 bits), **CRC-8 (`0x07`)** header check, `Constant` / `Verbatim` / `Fixed (order 0..4)` / `LPC (order 1..32)` subframes with **64-bit `int64` linear-predictor accumulation** (`eval_flac_lpc2_i64` .. `32`-tap generalization, immune to 32-bit overflow on 24/32-bit masters; the generalization clamps history samples to the subframe's own depth, up to 33 bits for a 32-bit side channel, where the seed clamps to 32), Coded Residual (`Rice` 4-bit & `Rice2` 5-bit parameters, partition order `0..15` accepted only when `block_size % 2^order == 0` and `block_size >> order > predictor_order`, which bounds the partition count by the block size), Mid-Side / Left-Side / Right-Side channel decorrelation (using `int64` `mid`/`side` reconstruction so 32-bit side channels (`bps + 1 = 33` bits!) never overflow), and **CRC-16 (`0x8005`)** frame footer verification! Includes a clean pure-Nitpick `Fixed`-predictor FLAC encoder for lossless recording.
- **Ogg (`RFC 3533`) + Opus (`RFC 6716` / `RFC 7845`, `src/codecs/ogg_opus.npk`)**:
  - Validates 27-byte `"OggS"` page headers, segment lacing tables (`<= 255` segments, max `65,307` B/page), and Ogg CRC-32 (`0x04C11DB7` direct MSB-first).
  - Parses `OpusHead` (accepts `version <= 15` per RFC 7845 §5.1, `channels` `1..2` for family `0` and `1..8` for family `1`, `pre_skip`, `input_sample_rate`, signed `Q7.8` `output_gain` applied as $10^{\text{gain} / (20 \times 256)}$, channel mapping families `0` and `1`) and `OpusTags`.
  - Enforces RFC 7845 `48 kHz` granule math (`audible_samples = max(0, granule_pos - pre_skip)`, end-page trimming, and `3,840`-sample / `80 ms` pre-roll convergence on bisection seek) and decodes RFC 6716 (as updated by RFC 8251) TOC + SILK / CELT / Hybrid Opus packets in pure Nitpick!

## 4. Repository Layout & Frozen 12-Port Contract (`PORT-AUD-01..12`)

Aligning directly with `LICENSE`, `README.md`, `research/`, `roadmap/`, and `src/` in `shaglama/npkaudio` (`ee13f39`):

```
npkaudio/
├── LICENSE                                  # Existing Apache-2.0
├── README.md                                # Linux PipeWire + Direct ALSA + RT DSP + RFC 9639 FLAC / Opus architecture
├── nitpick.toml                             # Pure Nitpick (--extra-picky=no-wildx); links nbridge::Shm for npkpw_drv
├── driver/
│   └── npkpw_drv.c                          # < 750-LOC D-149 NPKDRV03 seccomp-jailed PipeWire companion (isolates pw_node_activation!)
├── research/
│   └── NPKAUDIO-MASTER-BLUEPRINT.md         # This master blueprint
├── roadmap/
│   └── MILESTONES.md                        # Track A..F parallel execution checklist & CVE defense matrix
├── scripts/
│   ├── build.sh                             # npkc --extra-picky=no-wildx + optional npkpw_drv builder
│   ├── verify_seed.sh                       # Phase-0 seed -O0/-O2 parity + NIKOS SAFE gate
│   ├── verify_nikos_all.sh                  # NIKOS & npkprove gate across all 12 ports
│   └── run_headless_audio_ci.sh             # Deterministic offline render, FLAC RFC 9639 MD5, SRC SNR & RT-alloc audit
├── src/
│   ├── contracts/
│   │   ├── audio_types.npk                  # PORT-AUD-01: SampleFormat, ChannelLayout, StreamConfig, AudioDeviceInfo, AudioLimits, EAud*
│   │   └── spsc_rings.npk                   # PORT-AUD-02: Wait-free SpscPcmRing, SpscCmdRing, SpscRetireQueue & AudioClockPage
│   ├── backends/
│   │   ├── pipewire_shm_client.npk          # PORT-AUD-03: Pure-Nitpick NPKDRV03 client for npkpw_drv (sealed memfd ring + eventfd quantum loop)
│   │   ├── linux_alsa_pcm.npk               # PORT-AUD-04: Zero-C /dev/snd/pcmC*D* ioctl + mmap/SYNC_PTR backend (audio_tstamp never read, CVE-2026-157456; XRUN recovery)
│   │   └── offline_null_sink.npk            # PORT-AUD-05: Deterministic offline / headless quantum sink & live PipeWire->ALSA->Null failover router
│   ├── dsp/
│   │   ├── fixed_q30_biquad.npk             # PORT-AUD-06: Zero-subnormal Q2.30 mixer, gain/pan rampers & RBJ Audio-EQ-Cookbook biquads
│   │   ├── simd_mixer_limiter.npk           # PORT-AUD-07: MXCSR FTZ/DAZ simd<float32,4> 64-voice mixer, NaN scrubber & 64-sample true-peak limiter
│   │   └── resampler_polyphase.npk          # PORT-AUD-08: 147:160 Kaiser polyphase FIR (>96 dB SNR) + Q16.16 4-point Hermite fractional SRC
│   ├── codecs/
│   │   ├── wav_rf64.npk                     # PORT-AUD-09: Hardened WAV/RF64 PCM/Float/IMA-ADPCM reader & writer (CVE-2026-37555 64-bit budget guard)
│   │   ├── flac_rfc9639.npk                 # PORT-AUD-10: Pure-Nitpick RFC 9639 FLAC lossless decoder (CRC-8/16, int64 LPC, 33-bit side-ch) & encoder
│   │   └── ogg_opus.npk                     # PORT-AUD-11: Pure-Nitpick RFC 3533 Ogg + RFC 6716/7845 Opus decoder (pre_skip, Q7.8 gain, 80ms seek)
│   └── engine/
│       ├── retire_queue.npk                 # WP-AUD-03: Lock-free SpscRetireQueue janitor ring & pre-allocated voice arena
│       ├── master_clock.npk                 # WP-AUD-04: MasterAudioClock, audible_pts_us() over AudioClockPage
│       ├── mpris_hotplug.npk                # WP-AUD-24: npkbus MPRIS2 controls & sink hotplug
│       ├── earcons.npk                      # WP-AUD-25: Accessibility & build/test earcon synthesizer
│       └── audio_engine.npk                 # PORT-AUD-12: High-level AudioEngine, VoiceHandle, StreamingSource & MasterAudioClock (for npkvideo!)
└── tests/
    ├── test_spsc_and_rt_noalloc.npk         # Proves wait-free SPSC ring conservation & zero heap calls across 1,000,000 quanta
    ├── test_alsa_ioctl_and_failover.npk     # Verifies LP64 ALSA struct sizes/offsets, CVE-2026-157456 audio_tstamp quarantine & PipeWire->ALSA live failover
    ├── test_flac_rfc9639_vectors.npk        # Bit-exact MD5 verification against RFC 9639 16/24/32-bit test vectors + corrupt Rice/LPC rejection
    ├── test_codec_fuzz_quarantine.npk       # Malformed WAV/ADPCM, FLAC and Ogg/Opus corpus
    └── test_src_biquad_subnormals.npk       # Proves >96 dB 44.1<->48kHz SNR & 0% CPU spike across -200 dBFS exponential biquad decay!
```

| Port ID | Module Path | Exported Contracts | Consumers |
| :--- | :--- | :--- | :--- |
| **`PORT-AUD-01`** | `src/contracts/audio_types.npk` | `SampleFormat`, `ChannelLayout`, `StreamConfig`, `AudioDeviceInfo`, `AudioLimits`, `EAud*` | All `npkaudio` modules, `npkvideo`, `npkgui` |
| **`PORT-AUD-02`** | `src/contracts/spsc_rings.npk` | `SpscRingCounts`, `spsc_query_counts`, `SpscPcmRing`, `SpscCmdRing`, `AudioClockPage` | `PORT-AUD-03..05`, `PORT-AUD-12` |
| **`PORT-AUD-03`** | `src/backends/pipewire_shm_client.npk` | `PipeWireShmBackend` (`NPKDRV03` + `nbridge::Shm` + `eventfd` client for `npkpw_drv`) | `PORT-AUD-05`, `PORT-AUD-12` |
| **`PORT-AUD-04`** | `src/backends/linux_alsa_pcm.npk` | `AlsaPcmBackend` (direct `/dev/snd/pcmC*D*` `ioctl` + `mmap`/`SYNC_PTR` + `-EPIPE` recovery) | `PORT-AUD-05`, `PORT-AUD-12` |
| **`PORT-AUD-05`** | `src/backends/offline_null_sink.npk` | `OfflineAudioSink`, `AudioBackendRouter` (`PipeWire -> ALSA -> Null` sub-quantum failover) | `PORT-AUD-12`, headless CI |
| **`PORT-AUD-06`** | `src/dsp/fixed_q30_biquad.npk` | `Q30Sample`, `GainRampQ30`, `StereoPannerQ30`, `BiquadQ30` (`LPF`/`HPF`/`Peaking`/`Shelf`) | `PORT-AUD-12` |
| **`PORT-AUD-07`** | `src/dsp/simd_mixer_limiter.npk` | `enable_rt_ftz_daz`, `mix_voices_f32x4`, `TruePeakLimiter64` | `PORT-AUD-12` |
| **`PORT-AUD-08`** | `src/dsp/resampler_polyphase.npk` | `PolyphaseSrc147x160`, `HermiteFractionalSrc` (`+-500 ppm` drift trim) | `PORT-AUD-12`, `npkvideo` |
| **`PORT-AUD-09`** | `src/codecs/wav_rf64.npk` | `validate_wav_pcm_budget`, `WavReader`, `WavWriter` (`PCM`, `Float32`, `IMA-ADPCM`, `RF64`) | `PORT-AUD-12` |
| **`PORT-AUD-10`** | `src/codecs/flac_rfc9639.npk` | `eval_flac_lpc2_i64`, `FlacDecoder` (MD5-verified `RFC 9639`), `FlacFixedEncoder` | `PORT-AUD-12` |
| **`PORT-AUD-11`** | `src/codecs/ogg_opus.npk` | `OggDemuxer`, `OpusDecoder` (`RFC 6716`/`7845`, `pre_skip`, `Q7.8` gain, `80 ms` seek) | `PORT-AUD-12`, `npkvideo` WebM audio |
| **`PORT-AUD-12`** | `src/engine/audio_engine.npk` | `AudioEngine`, `VoiceHandle`, `MasterAudioClock` (`audible_pts_us()`) | `npkgui`, `npkvideo`, `noom`, `nitpick-ide` |

## 5. Parallel 28-Work-Package Execution Matrix (`WP-AUD-01..28`, 6 Concurrent Tracks)

- **Track A (`WP-AUD-01..04`) — Contracts, Wait-Free SPSC Rings & Monotonic Master Clock**
- **Track B (`WP-AUD-05..10`) — Linux PipeWire `NPKDRV03` Companion & Direct Kernel ALSA PCM `ioctl` Backend**
- **Track C (`WP-AUD-11..15`) — Hard-RT `Q2.30` / `simd<float32,4>` Mixer, Biquads, Polyphase SRC & True-Peak Limiter**
- **Track D (`WP-AUD-16..22`) — Pure-Nitpick Sans-I/O Codecs (`WAV/RF64`, `FLAC RFC 9639`, `Ogg-Opus RFC 6716/7845`)**
- **Track E (`WP-AUD-23..25`) — High-Level `AudioEngine`, Streaming Disk/Memory Voices & `npkbus` Media/Portal Integration**
- **Track F (`WP-AUD-26..28`) — NIKOS / `npkprove` Soundness Proofs, 2026 CVE Corpus & Offline Golden CI**

A WP writes only the files its row names, plus a unit test of its own at `tests/unit/<WP ID>.npk`. Where rows share a file (`part 1`, `part 2`, ...), each part depends on the one before it, so two of them never run at the same time.

| WP ID | Track | Work Package Title | Exclusive Writable File(s) | Primary Deliverables | Prerequisites | Verification Gate |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **`WP-AUD-01`** | A | Skeleton Init & `PORT-AUD-01` Audio Contracts | `nitpick.toml`, `scripts/build.sh`, `scripts/verify_seed.sh`, `src/contracts/audio_types.npk` | `nitpick.toml`, `src/contracts/audio_types.npk` (`SampleFormat`, `ChannelLayout`, `StreamConfig`, `AudioLimits`, `EAud*`) | Repo `ee13f39` | `AT-AUD-01` |
| **`WP-AUD-02`** | A | Wait-Free `SpscPcmRing` & `SpscCmdRing` (`PORT-AUD-02`) | `src/contracts/spsc_rings.npk` | Power-of-two acquire/release SPSC sample & command rings (`spsc_query_counts`) with `0` locks/allocs | `WP-AUD-01` | `AT-AUD-02`, `AT-AUD-06` |
| **`WP-AUD-03`** | A | Lock-Free `SpscRetireQueue` & Pre-Allocated Voice Arena | `src/engine/retire_queue.npk` | Non-RT janitor ring retiring finished sample buffers off the RT callback thread | `WP-AUD-02` | `AT-AUD-06` |
| **`WP-AUD-04`** | A | Monotonic `AudioClockPage` & `audible_pts_us` Master Clock | `src/engine/master_clock.npk` | Drift-free `written_frames - hw_delay_frames` microsecond clock (`whole_sec * 1e6 + rem * 1e6 / sr`) | `WP-AUD-02` | `AT-AUD-03` |
| **`WP-AUD-05`** | B | `npkpw_drv.c` `D-149` `NPKDRV03` PipeWire Helper | `driver/npkpw_drv.c` | `< 750`-LOC `C11` `libpipewire-0.3` process (`seccomp-bpf`, sealed `memfd`, sanitized proplist without `pipewire.*` access keys) | `WP-AUD-02` | `AT-AUD-04` |
| **`WP-AUD-06`** | B | Pure-Nitpick `PipeWireShmBackend` (`PORT-AUD-03`) | `src/backends/pipewire_shm_client.npk` | `nbridge::Shm` ring attachment, `eventfd` quantum loop, device enumeration & stream routing | `WP-AUD-05` | `AT-AUD-04` |
| **`WP-AUD-07`** | B | Linux Kernel ALSA `/dev/snd` Enumerator & `HW_REFINE`/`HW_PARAMS` | `src/backends/linux_alsa_pcm.npk` (part 1) | Pure-`sys()` `/dev/snd/controlC*` + `pcmC*D*p\|c` probe, `608`-byte `snd_pcm_hw_params` negotiation (`0xC2604110/11`) | `WP-AUD-01` | `AT-AUD-05` |
| **`WP-AUD-08`** | B | Linux ALSA `SW_PARAMS`, `mmap` / `SYNC_PTR` & `CVE-2026-157456` Guard (`PORT-AUD-04`) | `src/backends/linux_alsa_pcm.npk` (part 2) | `136`-byte `SW_PARAMS` (`0xC0884113`), `DATA`/`STATUS`/`CONTROL` `mmap` + `SYNC_PTR` (`0xC0884123`) & `TTSTAMP` (`0x40044103`) `CLOCK_MONOTONIC` `tstamp`, `audio_tstamp` never read | `WP-AUD-07` | `AT-AUD-05`, `AT-AUD-07` |
| **`WP-AUD-09`** | B | ALSA `-EPIPE` / `-ESTRPIPE` XRUN Recovery & `WRITEI`/`READI` Fallback | `src/backends/linux_alsa_pcm.npk` (part 3) | Sub-millisecond `PREPARE` (`0x00004140`) recovery on underrun/suspend + `24`-byte `snd_xferi` fallback | `WP-AUD-08` | `AT-AUD-05` |
| **`WP-AUD-10`** | B | `OfflineAudioSink` & Sub-Quantum `PipeWire -> ALSA -> Null` Failover (`PORT-AUD-05`) | `src/backends/offline_null_sink.npk`, `tests/test_alsa_ioctl_and_failover.npk` | Deterministic CI offline renderer + automatic mid-playback backend hot-swap if `npkpw_drv` exits | `WP-AUD-06`, `WP-AUD-09` | `AT-AUD-08` |
| **`WP-AUD-11`** | C | `Q2.30` Fixed-Point Gain/Pan Rampers & `int64` Accumulator (`PORT-AUD-06`) | `src/dsp/fixed_q30_biquad.npk` (part 1) | Click-free linear/exponential gain envelopes, constant-power `sin`/`cos` LUT panner, `0` floats | `WP-AUD-01` | `AT-AUD-09` |
| **`WP-AUD-12`** | C | `Q2.30` RBJ Audio-EQ-Cookbook Biquad Filter Bank | `src/dsp/fixed_q30_biquad.npk` (part 2) | Zero-subnormal `LPF`, `HPF`, `BPF`, `Notch`, `Peaking`, `LowShelf`, `HighShelf` (`Direct Form II Transposed`, `Q2.30` `a` / `Q6.26` `b` coefficients, `int64` state) | `WP-AUD-11` | `AT-AUD-09` |
| **`WP-AUD-13`** | C | `simd<float32, 4>` 64-Voice Mixer & `MXCSR` `FTZ/DAZ` Guard (`PORT-AUD-07`) | `src/dsp/simd_mixer_limiter.npk` (part 1) | Planar 4-wide SIMD voice summer, `0x8040` subnormal suppression, `NaN`/`Inf` bit-mask scrubber | `WP-AUD-02` | `AT-AUD-09`, `AT-AUD-10` |
| **`WP-AUD-14`** | C | `PolyphaseSrc147x160` & `HermiteFractionalSrc` (`PORT-AUD-08`) | `src/dsp/resampler_polyphase.npk` | Kaiser-windowed `44.1 <-> 48 kHz` polyphase FIR (`> 96 dB` SNR) + `Q16.16` 4-point Hermite drift resampler | `WP-AUD-11` | `AT-AUD-11` |
| **`WP-AUD-15`** | C | 64-Sample Lookahead `TruePeakLimiter64` | `src/dsp/simd_mixer_limiter.npk` (part 2) | Click-free `[-1.0, +1.0]` / `Q2.30` master bus ceiling limiter with smooth release envelope | `WP-AUD-13` | `AT-AUD-10` |
| **`WP-AUD-16`** | D | Hardened WAV / RF64 Reader & Writer (`PORT-AUD-09`) | `src/codecs/wav_rf64.npk` | `RIFF`/`RF64`/`ds64`, 8/16/24/32-bit PCM, scrubbed Float32, `EXTENSIBLE`, & `CVE-2026-37555` IMA-ADPCM guard | `WP-AUD-01` | `AT-AUD-12` |
| **`WP-AUD-17`** | D | `RFC 9639` FLAC Metadata, Sync, UTF-8 Index & CRC-8/CRC-16 Engine | `src/codecs/flac_rfc9639.npk` (part 1) | `"fLaC"`, `STREAMINFO` (34B), `SEEKTABLE`, 15-bit frame sync (`0xFFF8`/`0xFFF9`), CRC-8 (`0x07`) & CRC-16 (`0x8005`) tables | `WP-AUD-01` | `AT-AUD-13` |
| **`WP-AUD-18`** | D | `RFC 9639` FLAC Subframe, `int64` LPC (`1..32`) & Rice/Rice2 Decoder | `src/codecs/flac_rfc9639.npk` (part 2) | Constant/Verbatim/Fixed(`0..4`)/LPC(`1..32`) checked `int64` predictor, partition order `0..15` bounded by block size, 33-bit stereo decorrelation | `WP-AUD-17` | `AT-AUD-14` |
| **`WP-AUD-19`** | D | `RFC 9639` FLAC MD5 Verifier, Sample-Exact Seek & `FlacFixedEncoder` (`PORT-AUD-10`) | `src/codecs/flac_rfc9639.npk` (part 3), `tests/test_flac_rfc9639_vectors.npk` | Running decoded-PCM MD5 check against `STREAMINFO` + `SEEKTABLE` binary search + lossless Fixed(`0..4`) encoder | `WP-AUD-18` | `AT-AUD-14`, `AT-AUD-15` |
| **`WP-AUD-20`** | D | `RFC 3533` Ogg Framing, Page CRC-32 & `RFC 7845` `OpusHead`/`OpusTags` | `src/codecs/ogg_opus.npk` (part 1) | `"OggS"` 27B page parser, segment lacing (`<= 65,307` B), `0x04C11DB7` CRC-32, `pre_skip` & `Q7.8` gain | `WP-AUD-01` | `AT-AUD-16` |
| **`WP-AUD-21`** | D | `RFC 6716` Pure-Nitpick Opus Range Coder, SILK & CELT Frame Decoder (`PORT-AUD-11`) | `src/codecs/ogg_opus.npk` (part 2) | Entropy range decoder, SILK LP voice path, CELT MDCT music path, Hybrid combiner & `80 ms` pre-roll seek | `WP-AUD-20` | `AT-AUD-17` |
| **`WP-AUD-22`** | D | Codec Adversarial Fuzz & Truncated-Stream Quarantine Suite | `tests/test_codec_fuzz_quarantine.npk` | Malformed WAV/ADPCM, forged FLAC LPC/Rice, corrupt Ogg granule/lacing corpus (`0` panics, `0` leaks) | `WP-AUD-16`, `WP-AUD-19`, `WP-AUD-21` | `AT-AUD-18` |
| **`WP-AUD-23`** | E | Unified `AudioEngine`, `VoiceHandle` & Background Streaming Reader (`PORT-AUD-12`) | `src/engine/audio_engine.npk`, `tests/test_spsc_and_rt_noalloc.npk` | Double-buffered disk/memory codec feeder thread -> SPSC voice ring -> RT mixer graph | `WP-AUD-03`, `WP-AUD-04`, `WP-AUD-10`, `WP-AUD-12`, `WP-AUD-14`, `WP-AUD-15`, `WP-AUD-16`, `WP-AUD-19`, `WP-AUD-21` | `AT-AUD-19` |
| **`WP-AUD-24`** | E | `npkbus` MPRIS2 (`org.mpris.MediaPlayer2`) & XDG Audio Device Hotplug | `src/engine/mpris_hotplug.npk` | Zero-C D-Bus media transport controls + live headphones/HDMI sink switch notification via `npkbus` | `WP-AUD-23` | `AT-AUD-20` |
| **`WP-AUD-25`** | E | `npkgui` Accessibility Earcons & `nitpick-ide` Build/Test Notification Cues | `src/engine/earcons.npk` | Sub-5ms zero-latency UI earcon synthesizer & master volume/mute accessibility preferences | `WP-AUD-23` | `AT-AUD-20` |
| **`WP-AUD-26`** | F | NIKOS & `npkprove` Formal Soundness Gate Across All 12 Ports | `scripts/verify_nikos_all.sh` | `SROA -> ikos-pp -> ikos-analyzer` `0` errors / `0` warnings across `src/contracts`, `dsp`, `codecs`, `backends` | `WP-AUD-01..25` | `AT-AUD-21` |
| **`WP-AUD-27`** | F | `-O0` vs `-O2` Deterministic Offline Render & Subnormal CPU Benchmark | `tests/test_src_biquad_subnormals.npk` | Proves bit-exact `-O0 == -O2` `Q2.30` WAV/FLAC output & flat CPU time across `-200 dBFS` IIR decay | `WP-AUD-26` | `AT-AUD-09`, `AT-AUD-22` |
| **`WP-AUD-28`** | F | Release Packaging, API Guide & `run_headless_audio_ci.sh` Gate | `README.md`, `roadmap/MILESTONES.md`, `scripts/run_headless_audio_ci.sh` | Complete `README.md`, `roadmap/MILESTONES.md`, and 1-command headless Linux CI runner | `WP-AUD-27` | `AT-AUD-22` |

## 6. Verbatim Live-Verified Phase-0 Seed (`src/seed/npkaudio_seed.npk`)

Compiled directly with live `npkc --extra-picky=no-wildx` (`3f8b455` and `2ab8d2c`, static zero-libc Linux ELF `-O0` exit `0` == `-O2` exit `0`) and is NIKOS-clean (`SROA -> ikos-pp -> ikos-analyzer`: **`48` checks: `48` ok, `0` unreachable, `0` errors, `0` warnings**). This covers the calls the harness makes with fixed arguments, not every input, and NIKOS does not model Nitpick traps such as `IntOverflow`; discharge `npkc --obligations` for those.

```nitpick
// Phase-0 Executable Seed & NIKOS Formal Soundness Harness for npkaudio (shaglama/npkaudio, Linux-only).
mod:npkaudio_seed;

pub fixed uint32:FLAC_SYNC_14BIT = 16382u32;      // 0x3FFE per RFC 9639 (Dec 2024)
pub fixed uint32:OGGS_MAGIC_LE   = 1399285583u32; // "OggS" = 0x5367674F

// 1. 64-Bit Checked WAV / RF64 / IMA-ADPCM Frame & Byte Calculator (defeats libsndfile CVE-2026-37555 32-bit multiply overflow!).
pub func:validate_wav_pcm_budget = int64(int64:num_blocks, int64:samples_per_block, int64:channels, int64:bytes_per_sample, int64:max_pcm_bytes) pure never fails {
    if ((num_blocks < 0i64) || (num_blocks > 1073741824i64)) { pass (0i64 - 1i64); }
    if ((samples_per_block < 1i64) || (samples_per_block > 65536i64)) { pass (0i64 - 1i64); }
    if ((channels < 1i64) || (channels > 8i64)) { pass (0i64 - 1i64); }
    if ((bytes_per_sample < 1i64) || (bytes_per_sample > 4i64)) { pass (0i64 - 1i64); }
    int64:cap = is (max_pcm_bytes < 0i64) : 0i64 : (is (max_pcm_bytes > 2147483648i64) : 2147483648i64 : max_pcm_bytes);
    int64:total_frames = num_blocks * samples_per_block;
    int64:frame_stride = channels * bytes_per_sample;
    int64:total_bytes = total_frames * frame_stride;
    if (total_bytes > cap) { pass (0i64 - 1i64); }
    pass total_bytes;
};

// 2. Wait-Free SPSC Audio Ring Buffer Available/Writable Invariant (`0` locks, `0` allocations on RT thread).
#[derive(Copy)]
pub struct:SpscRingCounts = {
    bool:valid;
    int64:readable_frames;
    int64:writable_frames;
};

pub func:spsc_query_counts = SpscRingCounts(int64:write_head, int64:read_tail, int64:cap_frames) pure never fails {
    if ((cap_frames < 64i64) || (cap_frames > 1048576i64)) {
        pass SpscRingCounts{ valid: false, readable_frames: 0i64, writable_frames: 0i64 };
    }
    if ((write_head < read_tail) || (read_tail < 0i64) || (write_head > 4611686018427387900i64)) {
        pass SpscRingCounts{ valid: false, readable_frames: 0i64, writable_frames: 0i64 };
    }
    int64:used = write_head - read_tail;
    if (used > cap_frames) {
        pass SpscRingCounts{ valid: false, readable_frames: 0i64, writable_frames: 0i64 };
    }
    pass SpscRingCounts{ valid: true, readable_frames: used, writable_frames: cap_frames - used };
};

// 3. RFC 9639 FLAC 2-Tap Checked 64-Bit Linear Predictor Step (prevents 32-bit LPC accumulator wrap on 24/32-bit PCM!).
// Samples are clamped to 33 bits, not 32: the side channel of a 32-bit stereo stream needs the extra bit.
pub func:eval_flac_lpc2_i64 = int64(int64:s_prev1, int64:coeff1, int64:s_prev2, int64:coeff2, int64:qlp_shift, int64:residual) pure never fails {
    int64:sp1 = is (s_prev1 < (0i64 - 4294967296i64)) : (0i64 - 4294967296i64) : (is (s_prev1 > 4294967295i64) : 4294967295i64 : s_prev1);
    int64:sp2 = is (s_prev2 < (0i64 - 4294967296i64)) : (0i64 - 4294967296i64) : (is (s_prev2 > 4294967295i64) : 4294967295i64 : s_prev2);
    int64:c1 = is (coeff1 < (0i64 - 32768i64)) : (0i64 - 32768i64) : (is (coeff1 > 32767i64) : 32767i64 : coeff1);
    int64:c2 = is (coeff2 < (0i64 - 32768i64)) : (0i64 - 32768i64) : (is (coeff2 > 32767i64) : 32767i64 : coeff2);
    int64:sh = is (qlp_shift < 0i64) : 0i64 : (is (qlp_shift > 31i64) : 31i64 : qlp_shift);
    int64:res = is (residual < (0i64 - 2147483648i64)) : (0i64 - 2147483648i64) : (is (residual > 2147483647i64) : 2147483647i64 : residual);
    int64:acc = (sp1 * c1) + (sp2 * c2);
    int64:pred = acc >> sh;
    pass (pred + res);
};

pub func:nikos_proof_harness = int32() never fails {
    if ((raw validate_wav_pcm_budget(1000i64, 512i64, 2i64, 2i64, 16777216i64)) != 2048000i64) { pass 1i32; }
    if ((raw validate_wav_pcm_budget(10000000i64, 4096i64, 2i64, 2i64, 16777216i64)) != (0i64 - 1i64)) { pass 2i32; }

    SpscRingCounts:rc = raw spsc_query_counts(1536i64, 1024i64, 2048i64);
    if ((!rc.valid) || (rc.readable_frames != 512i64) || ((rc.readable_frames + rc.writable_frames) != 2048i64)) { pass 3i32; }

    int64:next_s = raw eval_flac_lpc2_i64(5000000i64, 2048i64, 4000000i64, 0i64 - 1024i64, 10i64, 25i64);
    if (next_s != 6000025i64) { pass 4i32; }
    if ((raw eval_flac_lpc2_i64(3000000000i64, 1i64, 0i64, 0i64, 0i64, 0i64)) != 3000000000i64) { pass 5i32; }

    pass 0i32;
};

func:main = int32(cstring[]:argv) {
    if (argv.len < 0i64) { exit 2i32; }
    exit (raw nikos_proof_harness());
};

// Exit codes: nitpick-libs/PLAYBOOK.md section 3 (DriverLeak = 103 is this stack's own; the PLAYBOOK assigns none).
func:failsafe = int32(Error:e) {
    pick (e) {
        (OutOfBounds)       { exit 94i32; },
        (IntOverflow)       { exit 93i32; },
        (DivByZero)         { exit 97i32; },
        (DivOverflow)       { exit 98i32; },
        (ShiftRange)        { exit 115i32; },
        (LimitViolated)     { exit 109i32; },
        (DecreasesViolated) { exit 108i32; },
        (HeapOom)           { exit 92i32; },
        (HeapBadRequest)    { exit 91i32; },
        (StackExhausted)    { exit 106i32; },
        (MachineFault)      { exit 107i32; },
        (Unreachable)       { exit 95i32; },
        (WildLeak)          { exit 96i32; },
        (DriverLeak)        { exit 103i32; },
        (*)                 { exit 99i32; }
    }
    exit 9i32;
};
```

## 7. 22 Measurable Acceptance Gates (`AT-AUD-01..22`)

1. **`AT-AUD-01` (Strict Picky Compilation)**: `100%` of `src/` and `tests/` compile under `npkc --extra-picky=no-wildx` with zero `wild` types, zero `DEF-235` reserved identifiers, and zero in-process C `.so` dependencies.
2. **`AT-AUD-02` (Wait-Free SPSC Conservation)**: `SpscPcmRing` and `SpscCmdRing` maintain `readable_frames + writable_frames == cap_frames` across `10,000,000` concurrent producer/consumer transfers with zero torn frames.
3. **`AT-AUD-03` (Monotonic Master Clock Accuracy)**: `audible_pts_us` matches exact analytical `int128` microsecond time within `<= 1 us` across `10` simulated hours at `44,100 Hz`, `48,000 Hz`, `96,000 Hz`, and `192,000 Hz` without 64-bit multiplication overflow.
4. **`AT-AUD-04` (`npkpw_drv` `D-149` PipeWire Isolation)**: `npkpw_drv` runs under `NPKDRV03` supervision with sealed `memfd` (`F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL`), `eventfd` quantum latency `<= 5.3 ms` (`256` frames @ `48 kHz`), and rejects `pipewire.client.access` proplist injection.
5. **`AT-AUD-05` (Direct Linux ALSA UAPI Parity)**: `linux_alsa_pcm.npk` verifies LP64 `sizeof(snd_pcm_hw_params) == 608`, `sizeof(snd_pcm_sw_params) == 136`, and `sizeof(snd_pcm_status) == 152`, negotiates playback/capture on Linux ALSA (`snd-aloop` / hardware card), and recovers from injected `-EPIPE` XRUNs via `SNDRV_PCM_IOCTL_PREPARE` (`0x00004140`).
6. **`AT-AUD-06` (Hard-RT Zero-Alloc / Zero-Lock / Zero-Syscall Audit)**: Symbol & syscall trace (`perf` / `strace -e trace=%memory,futex`) across `1,000,000` RT quantum callbacks records **`0` heap allocations, `0` `futex` calls, and `0` blocking syscalls**.
7. **`AT-AUD-07` (`CVE-2026-157456` Kernel Infoleak Defense)**: Every `SNDRV_PCM_IOCTL_STATUS` (`0x80984120`) call passes a zeroed `152`-byte `snd_pcm_status`; no code path reads, logs, stores, or forwards `audio_tstamp_data` (offset `92`) or `audio_tstamp` (offset `96`); and `SNDRV_PCM_IOCTL_TTSTAMP` (`0x40044103`) selects `SNDRV_PCM_TSTAMP_TYPE_MONOTONIC` (`1`) before the first `tstamp` is used.
8. **`AT-AUD-08` (Live `SIGKILL` `npkpw_drv -> ALSA -> Null` Failover)**: Sending `SIGKILL` to `npkpw_drv` mid-stream fails over to `AlsaPcmBackend` (or `OfflineAudioSink` in container CI) with `0` application crash and uninterrupted monotonic `MasterAudioClock` progression.
9. **`AT-AUD-09` (Subnormal Immunity & `-O0 == -O2` Fixed-Point Determinism)**: Feeding a `-12 dBFS` impulse followed by `10` seconds of silence into a high-Q `BiquadQ30` and `simd<float32, 4>` filter exhibits **`0%` CPU execution-time spike** as amplitude crosses `10^-38`, and `Q2.30` outputs match bit-for-bit between `-O0` and `-O2`.
10. **`AT-AUD-10` (`NaN`/`Inf` Scrubbing & True-Peak Limiting)**: Injecting `NaN`, `+Inf`, `-Inf`, and `+24 dBFS` hot signals into `mix_voices_f32x4` produces strictly finite output clamped within `[-1.0, +1.0]` with `< 0.1%` THD below threshold.
11. **`AT-AUD-11` (`147:160` Polyphase SRC Signal-to-Noise Ratio)**: `1 kHz` `-3 dBFS` sine wave resampled `44,100 Hz -> 48,000 Hz -> 44,100 Hz` achieves **`> 96.0 dB` SINAD** and `< 0.02 dB` passband ripple (`20 Hz..20 kHz`).
12. **`AT-AUD-12` (`CVE-2026-37555` WAV/RF64/ADPCM Budget Proof)**: Forged WAV IMA-ADPCM headers with `num_blocks * samples_per_block > 2^31` are rejected deterministically with `EAudPcmBudgetExceeded` prior to buffer allocation; valid 8/16/24/32-bit PCM, Float32, and RF64 round-trip losslessly.
13. **`AT-AUD-13` (`RFC 9639` FLAC Frame & CRC Integrity)**: Corrupting any single bit after the sync code in a FLAC frame header or in a subframe makes the frame fail with `EAudFlacHeaderCrc8Mismatch` (`0x07`), `EAudFlacFooterCrc16Mismatch` (`0x8005`), or an earlier typed error for a reserved value; a corrupted sync code is not accepted as a frame.
14. **`AT-AUD-14` (`RFC 9639` FLAC 16/24/32-Bit Bit-Exact MD5 Parity)**: Pure-Nitpick `FlacDecoder` decodes the IETF `flac-test-files` `subset/` set, `uncommon/05` (32-bit), and `uncommon/09` (Rice partition order 15), plus project-generated 32-bit Mid-Side LPC-32 streams requiring 33-bit side reconstruction and 64-bit LPC accumulators, with **100% matching `STREAMINFO` MD5 digests**.
15. **`AT-AUD-15` (FLAC Lossless Round-Trip)**: Encoding PCM via `FlacFixedEncoder` and decoding via `FlacDecoder` reproduces the input samples bit-for-bit (`0` LSB error).
16. **`AT-AUD-16` (`RFC 3533` / `RFC 7845` Ogg-Opus Header, `pre_skip` & Gain)**: `OggDemuxer` rejects corrupt Ogg CRC-32 pages, trims exact `pre_skip` samples at `48 kHz`, and applies `OpusHead` `Q7.8` output gain within `0.005 dB`.
17. **`AT-AUD-17` (`RFC 6716` Opus Conformance & `80 ms` Seek Convergence)**: Pure-Nitpick `OpusDecoder` passes the RFC 8251 SILK, CELT, and Hybrid test vectors under the `opus_compare` quality threshold with the reference decoder's final range-coder state (RFC 6716 §6) and converges cleanly after `3,840`-sample (`80 ms`) pre-roll seek.
18. **`AT-AUD-18` (Zero-Panic Adversarial Codec Fuzz Gate)**: `100,000` mutated WAV, RF64, FLAC, and Ogg-Opus inputs produce `0` `failsafe` traps, `0` OOB reads, and `0` leaked arena bytes; a reused `FlacFixedEncoder` leaks nothing across `10,000` streams (`CVE-2026-137081` class).
19. **`AT-AUD-19` (Gapless Streaming & 64-Voice Polyphony)**: `AudioEngine` streams disk-backed FLAC and Ogg-Opus tracks gaplessly alongside `64` active one-shot UI/game voices at `< 1.5%` single-core x86_64 CPU load (`48 kHz`, `256`-frame quantum).
20. **`AT-AUD-20` (`npkbus` MPRIS2 & Device Hotplug)**: `npkaudio` publishes `org.mpris.MediaPlayer2.Player` controls over `npkbus` and transitions across sink hotplug events cleanly without dropping voice handles.
21. **`AT-AUD-21` (NIKOS Formal Verification Gate)**: `ikos-analyzer` reports **`0` errors and `0` warnings (`SAFE`)** across `npkaudio_seed.npk` (`48` checks) and all pure DSP/codec/ring modules.
22. **`AT-AUD-22` (Headless Linux CI Reproducibility)**: `scripts/run_headless_audio_ci.sh` passes end-to-end in an audio-hardware-free Linux container in `< 45` seconds.

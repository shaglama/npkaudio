Model: Neon
Date: 2026-12-27
Project: `npkaudio` (Linux-Native Real-Time PipeWire / Direct-ALSA Audio Engine, Wait-Free Fixed/SIMD DSP Graph & Pure-Nitpick WAV/FLAC/Ogg-Opus Codec Suite)
Target Repository: `https://github.com/shaglama/npkaudio` (initial commit `ee13f391ae38df9947c4ae01350300885b836189`, `Apache-2.0`)
Platform Scope: **100% Linux-Focused** (Zero Windows WASAPI or macOS CoreAudio shims; `D-149` `NPKDRV03` PipeWire `nbridge::Shm` companion + zero-C Linux Kernel ALSA PCM `/dev/snd/pcmC*D*` `ioctl` backend for hosts with no sound server + null sink)
Companion Repositories: `npkvideo` (`bcd6a8d`), `npkcompress` (`e934f11`), `npkbus` (`b0e6b5c`), `npkgui` (`80aed38`)
Mandate: `safety > correctness > performance > all else` (`100% --extra-picky=no-wildx`, zero in-process C audio libraries, zero RT-thread allocations, locks and traps with one bounded wait per quantum, `RFC 9639` FLAC + `RFC 6716`/`7845` Ogg-Opus + RF64 WAV, Z3/`npkprove` + NIKOS `SAFE`)

# `npkaudio` Master Architecture & Parallel Implementation Blueprint

## 1. Executive Mandate & Linux-Native Dual-Backend Audio Architecture

**`shaglama/npkaudio`** (`NPKAudio -- Audio library in Nitpick`, initial commit `ee13f391ae38df9947c4ae01350300885b836189`) is Nitpick's **Linux-native, real-time audio playback, mixing, DSP, and lossless/low-latency codec foundation** (capture is deferred, section 1.2). It powers UI sound cues, accessibility screen-reader cues, game/editor spatial audio (`noom`), real-time synthesis, and the **hardware-consumed master sample clock** to which `npkvideo` (`PORT-VID-11`) locks lip-sync within the **ATSC IS-191 `[-15 ms, +45 ms]`** window (`video_pts - audio_clock`: sound leads by at most `15 ms`, lags by at most `45 ms`).

Linking `libpipewire-0.3`, `libpulse`, `libasound` (`alsa-lib`), `libsndfile`, `libFLAC`, or `libvorbis` directly into a Nitpick process violates **`D-149`** and imports two distinct failure modes:
1. **Codec & Transport Memory-Safety CVEs**: 32-bit sample/block multiplication overflows (`libsndfile` **`CVE-2026-37555`**), negative lap-count stack overflows (`libvorbis` **`CVE-2026-137079`**), encoder heap leaks (`libFLAC` **`CVE-2026-137081`**), PipeWire Pulse-layer sandbox escapes (**`CVE-2026-5674`**), and kernel stack infoleaks through an uninitialized audio timestamp (Linux ALSA **`CVE-2026-157456`**, Dec 22, 2026).
2. **PipeWire Transport `memfd` ABI Drift**: While PipeWire's Unix domain socket wire framing (`16`-byte message header + `8`-byte-aligned `SPA_POD`, [docs.pipewire.org/page_native_protocol.html](https://docs.pipewire.org/page_native_protocol.html)) is documented, PipeWire 1.6.12 explicitly documents that **`struct pw_node_activation` inside the shared real-time transport `memfd` is internal and NOT ABI-stable across PipeWire minor updates**. Any pure-socket client that hardcodes `pw_node_activation` struct offsets risks silent memory corruption or broken quantum wakeups whenever a Linux distribution updates PipeWire!

`npkaudio` solves both problems cleanly with a **Three-Tier Linux-Only Architecture**:

1. **Tier 1 (Desktop Linux Default — `npkpw_drv` PipeWire Companion via `D-149` `NPKDRV03` + `nbridge::Shm`)**:
   - A small, audited `C11` helper (`driver/npkpw_drv.c`, budget `< 750` LOC, `seccomp-bpf` filtered, no `AF_INET`/`AF_INET6` sockets) links `libpipewire-0.3` out of process, so PipeWire's own library handles `pw_node_activation` on any distribution's PipeWire `1.x`. `spawn_driver` starts it with an empty environment and descriptors `0..3` only, and the `NPKDRV03` handshake carries no application data, so the first driver call, `pw_open`, passes `XDG_RUNTIME_DIR` (and `PIPEWIRE_REMOTE` if set) as byte slices and the helper applies them with `setenv` before `pw_init`; without them the PipeWire socket cannot be found. The helper runs three threads: the main thread in the `npkdrv_next` loop, a `pw_thread_loop` for the PipeWire connection (every `pw_*` call from the main thread is made under `pw_thread_loop_lock`), and PipeWire's own data thread, which runs `on_process`.
   - Between `npkaudio` (pure Nitpick) and `npkpw_drv` the ABI is Nitpick-owned and fixed by section 4.2: one single-producer/single-consumer (`SPSC`) playback ring of interleaved `int32` frames (`S32_LE`: the engine's `Q2.30` output after the limiter, shifted left by one with saturation) and an `AudioClockPage` (`snap_mono_ns`, `written_frames`, `hw_delay_frames`, `quantum_frames`, `rate_hz`, `xrun_count` behind a sequence counter), both at fixed offsets inside the bulk region of the bridge's one sealed `memfd` (`nbridge` seals it `F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL`). The bridge maps exactly one region and its handshake passes exactly one descriptor, so the design uses no second `memfd` and no `eventfd`: `on_process` copies what the ring holds into the PipeWire buffer (silence, and one more in `xrun_count`, for what is missing), publishes the clock page, increments a 32-bit wake counter in the shared region and calls `FUTEX_WAKE` on it; the Nitpick real-time thread sleeps in a timed `FUTEX_WAIT` on the same word. The helper never waits for the Nitpick process, so a stalled or dead client costs silence, not a stuck PipeWire graph.
   - Latency on this path is the ring fill (the engine keeps `EngineConfig.ring_target_quanta`, default `2`, quanta queued) plus PipeWire's quantum and the device delay. The quantum belongs to the graph (commonly `1024` frames at `48 kHz`, `21.3 ms`); the stream asks for `node.latency = 256/48000` and takes what it is given, which the clock page reports.
2. **Tier 2 (Zero-C Direct Linux Kernel ALSA PCM `/dev/snd/pcmC*D*p` `ioctl` Backend)**:
   - For embedded appliances, kiosks and headless machines that run no sound server, `npkaudio` speaks to the kernel's stable `<sound/asound.h>` UAPI through `sys(SYS_ioctl, ...)` and `sys(SYS_mmap, ...)`, with no `libasound.so`. It is chosen at start-up when no PipeWire socket exists. It is not a live fallback on a desktop: a raw `hw` PCM node is exclusive, and while PipeWire (or PulseAudio, or JACK) runs it holds the device, so the open fails with `EBUSY`. Section 2.1.1 lists what this backend must do itself because there is no `alsa-lib` plugin layer under it.
3. **Tier 3 (Null Sink: Deterministic Offline Mode and Wall-Clock Mode)**:
   - Offline mode is a cycle-exact virtual quantum clock for headless CI, `npkvideo` A/V sync regression tests, and faster-than-realtime golden WAV/FLAC export. Wall-clock mode paces the same sink with `CLOCK_MONOTONIC`; it is what the engine runs on when no device can be opened, so the master clock keeps advancing and video keeps playing, without sound.

**Backend selection and recovery (`AudioBackendRouter`, `PORT-AUD-05`).** At start: PipeWire if `$XDG_RUNTIME_DIR/pipewire-0` (or the socket `PIPEWIRE_REMOTE` names) exists and the helper connects; otherwise ALSA if a playback node opens; otherwise the wall-clock null sink. When the helper dies, or its wake stops for two quanta (at most `50 ms`), the real-time thread switches itself to wall-clock pacing in that same wait, so the mix and the master clock continue. The control task then reaps the bridge and respawns the helper (three attempts, `250 ms`, `1 s` and `4 s` after the fault), and only when all three fail does it try ALSA, which succeeds only if no sound server holds the device. Each switch keeps `MasterAudioClock` continuous (section 4.2). The backend in use is reported as `AudioBackendKind` in `EngineStatus`, so an application is never told that audio is playing when it is going to the null sink.

### 1.1 What Nitpick Provides for This Design

Checked against `nitpick/meta/specs` and `nitpick/lib` at the compiler pin; each item changes how the engine is built.

- **Threads are lexical.** A thread is a `thread async func:name = NIL(...) joins <fixed Duration> { ... }` started by `drop name(args)` (D-181). It cannot outlive the scope that started it, and a join that passes its deadline traps. `npkaudio` therefore cannot start a thread inside a constructor and return. `PORT-AUD-12` exports two thread bodies, `audio_rt_thread` and `audio_feeder_thread`, and one task, `audio_control_task`, which the application starts with `drop` from a scope that lives as long as the engine does (normally `main`); `audio_engine_create` only allocates. Each body returns when the shared `stop` flag is set, and every wait in it is bounded by `100 ms`, far inside the `2 s` join deadline.
- **What crosses a spawn.** Plain data and channel endpoints cross by value; a borrow does not, and a checked pointer to atomic storage does not yet (`NITPICK-BORROW-004`; the amendment to D-180 that allows it is recorded in `DECISIONS.md` as not landed). The rings and the shared engine state are therefore one `wild` block (or the bridge mapping) whose address is passed to each thread as an `int64`, and every shared word is read and written through `atomic_from_ptr`. This is outside the borrow checker: the single-producer/single-consumer discipline is argued in `spsc_rings.npk` and tested by `AT-AUD-02`, and `wild` is confined to the modules `AT-AUD-01` lists.
- **Atomics are sequentially consistent only** (D-016): `.load()`, `.store(v)`, `.swap(v)`, `.fetch_add(v)`, `.fetch_sub(v)`, `.compare_exchange(old, new)`. There is no acquire/release spelling. A store costs one locked instruction on x86-64 and each ring does two per quantum.
- **A trap ends the process.** A trap on any thread stops every thread and runs `failsafe` (D-063), so an `IntOverflow` or `OutOfBounds` on the audio thread or in a decoder takes the host application, and its unsaved work, with it. Real-time and codec code is written so that it cannot trap: sample arithmetic uses `int64` intermediates with explicit saturation or the wrapping operators (`+%`, `-%`, `*%`); every index is masked or range-checked before use and a bad one is returned as an error value; every `while` measure comes from a validated count; and `npkc --obligations` is discharged for `src/contracts/spsc_rings.npk`, `src/dsp` and the real-time callback (`AT-AUD-21`).
- **No inline assembly and no `MXCSR` access.** `asm` is specified and not built, and no builtin reaches the control register, so flush-to-zero and denormals-are-zero cannot be enabled. Section 3.1 law 3 says what replaces them.
- **Floats and SIMD.** `flt32` and `flt64` have `+ - * /` and `#sqrt`; there is no `sin`, `cos`, `exp`, `log` or `pow`, and no way to read a float's bits. `simd<T, N>` has elementwise arithmetic, comparisons that give `simd<bool, N>`, and reductions; it has no select, no elementwise minimum or maximum, and no shuffle, and an integer lane's `+ - *` traps on overflow. `src/dsp/fixed_math.npk` (`WP-AUD-11`) supplies integer `sin`/`cos`, `2^x`, decibel conversion and the Bessel series for the Kaiser window. Kernels are written as plain loops that `opt -O2` vectorises; `simd<>` is used only where a benchmark shows it faster.
- **The Bridge** (`lib/nbridge.npk`) has one owner and serial `dispatch`. The control task owns it; the real-time thread touches only the PCM ring, the clock page and the wake word through their addresses. The control task must see the real-time thread acknowledge the `backend_gen` counter before `bridge_reap` unmaps the region. Everything the helper writes is untrusted: ring indices go through `spsc_query_counts`, and clock fields are clamped (section 4.2).
- **Real-time priority.** `sched_setscheduler` needs `RLIMIT_RTPRIO` or `CAP_SYS_NICE`, which a desktop user normally lacks. `audio_control_task` first tries `sched_setscheduler(tid, SCHED_FIFO | SCHED_RESET_ON_FORK, prio)` directly; on `EPERM` it asks `org.freedesktop.RealtimeKit1` on the system bus through `npkbus` (`PORT-BUS-08`): read `MaxRealtimePriority` and `RTTimeUSecMax`, set `RLIMIT_RTTIME` to at most that value with `prlimit64` (rtkit refuses a process without it, and the kernel sends `SIGXCPU` to a thread that exceeds it without blocking, so the callback's worst case must stay well under it), then call `MakeThreadRealtimeWithPID(pid, tid, min(10, max))`. If that fails it calls `MakeThreadHighPriorityWithPID` (nice level), and if that fails the thread runs at normal priority with `ring_target_quanta` raised to `4`. The grant is reported in `EngineStatus.rt_grant`; a refusal is not an error. Inside a Flatpak the same calls go to `org.freedesktop.portal.Realtime` on the session bus. The helper's data thread is PipeWire's own business (its `module-rt` makes the same requests), and the `seccomp` filter must allow what that needs.

### 1.2 First-Release Scope

- **Capture is deferred.** No consumer in the 17 repositories records audio. The capture constants in section 2.1 stay because they were verified, but no work package opens a capture stream, `PORT-AUD-12` has no capture call, and the helper creates no capture stream.
- **The `flt32` mixing kernel is optional** and off by default (section 3.1 law 3); the default path is fixed point from decoder to device.
- **MPRIS is not here.** The MPRIS2 server is `npkbus`'s (`MprisPlayer`, `PORT-BUS-10`, `WP-BUS-22`) and the application binds it to its player (`WP-F3I-05`). `npkaudio` uses `npkbus` for the rtkit and portal calls above and for nothing else.
- **Codecs.** WAV, FLAC and Opus are in. AAC-LC is specified as `WP-AUD-31` and deferred to the second release unless the owner promotes it; section 3.2 says what that means for MP4 files. MP3, Vorbis, AC-3 and the rest are not planned.
- **One mix rate, stereo.** The engine mixes two channels at one rate fixed at creation. Sources with more channels are downmixed when decoded; devices with more channels get silence in the extra ones.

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
| `SNDRV_PCM_IOCTL_READI_FRAMES` | `24` B | `0x80184151` | `2149073233` | Interleaved capture frame read (`struct snd_xferi`); capture is deferred (section 1.2). |
| `SNDRV_PCM_IOCTL_HW_FREE` | `0` B | `0x00004112` | `16658` | Release the hardware parameters before renegotiating or closing. |
| `SNDRV_PCM_IOCTL_DELAY` | `8` B | `0x80084121` | `2148024609` | Frames between `appl_ptr` and the converter, for `hw_delay_frames`. |
| `SNDRV_PCM_IOCTL_RESUME` | `0` B | `0x00004147` | `16711` | Resume after `-ESTRPIPE` (system suspend); `-ENOSYS` means `PREPARE` instead. |
| `SNDRV_CTL_IOCTL_CARD_INFO` | `376` B | `0x81785501` | `2172146945` | On `/dev/snd/controlC*`: card id and name for `AudioDeviceInfo`. |
| `SNDRV_CTL_IOCTL_PCM_NEXT_DEVICE` | `4` B | `0x80045530` | `2147767600` | On `controlC*`: iterate the card's PCM device numbers, starting from `-1`. |
| `SNDRV_CTL_IOCTL_PCM_INFO` | `288` B | `0xC1205531` | `3240121649` | On `controlC*`: name, direction and subdevice count of one PCM device without opening it. |

### 2.1.1 What the Direct Backend Does Without `alsa-lib`

`alsa-lib` is where `default`, `plughw`, `dmix`, format conversion, rate conversion and device names live. A raw `/dev/snd/pcmC<c>D<d>p` node has none of them, so `linux_alsa_pcm.npk` supplies what it needs and states what it lacks:

1. **Enumeration**: `getdents64` on `/dev/snd`; for each `controlC<c>`, `CARD_INFO`, then `PCM_NEXT_DEVICE` until it returns `-1`, with `PCM_INFO` (`stream = 0`, playback) for each device. The default device is the first playback device of the lowest-numbered card unless `EngineConfig.alsa_card` and `alsa_device` name another. There are no string device names.
2. **Open** with `O_RDWR | O_NONBLOCK | O_CLOEXEC`: a blocking open of a busy device sleeps until it is free. `EBUSY` is `EAudDeviceBusy` (another program, usually a sound server, holds it), `EACCES` is `EAudDevicePermission` (the user has neither the seat's ACL nor the `audio` group).
3. **No mixing**: while `npkaudio` holds the node no other program can play through it, and the reverse. This is acceptable on an appliance and is why this backend is not offered while a sound server runs.
4. **Negotiation**: start from a `snd_pcm_hw_params` with every mask bit set, every interval full and `rmask = 0xFFFFFFFF`, call `HW_REFINE`, then fix one parameter at a time, refining after each and moving to the next candidate on `-EINVAL`: access (`MMAP_INTERLEAVED`, else `RW_INTERLEAVED`), format (`S32_LE`, `S24_LE`, `S24_3LE`, `S16_LE`, `FLOAT_LE`), channels (`2`, else the smallest count above `2`, else `1`), rate (the mix rate, else `48,000`, else `44,100`, else the supported rate nearest the mix rate), period size (nearest to `EngineConfig.quantum_frames`, default `256`), buffer size (four periods, else the smallest the device allows above two). Then `HW_PARAMS`. Many devices accept one format and two channels only.
5. **Conversion at the device edge**: `Q2.30` to the negotiated format (TPDF dither when the target is 16-bit), stereo to the device's channel count (duplicate to mono, silence in channels above two), and the master rate converter of section 3.1 law 4 when the device refused the mix rate.
6. **Software parameters**: `avail_min` one period, `start_threshold` two periods, `stop_threshold` the buffer size, `silence_size` `0`, `tstamp_mode` `NONE`.
7. **Transfer and wake**: the real-time thread waits in `ppoll(POLLOUT)` on the PCM descriptor with a `100 ms` timeout, writes into the mapped ring at `appl_ptr % buffer_size` and stores the new `appl_ptr` in the mapped control page. A mapped transfer does not start the stream, so the first fill is followed by `START`. When `info` has `SNDRV_PCM_INFO_SYNC_APPLPTR` (`0x20`), or the status and control pages cannot be mapped (`-ENXIO`), every commit is followed by `SYNC_PTR`. Without `MMAP_INTERLEAVED` the transfer is `WRITEI_FRAMES`. The clock snapshot is `hw_ptr` from the status page paired with the thread's own `mono_now()`.
8. **Recovery**: an underrun (`-EPIPE`, or state `XRUN`) is `PREPARE`, one period of silence, `START`, and one more in `xrun_count`. A suspend (`-ESTRPIPE`) is `RESUME`, retried while it returns `-EAGAIN` for at most `1 s`, then `PREPARE` if it returns `-ENOSYS`. An unplugged device (`-ENODEV`, `POLLERR | POLLNVAL`, or state `DISCONNECTED`) closes the backend and hands control to the router.
9. **Hot-plug**: the control task watches `/dev/snd` with `inotify` (`IN_CREATE | IN_DELETE`) and re-enumerates; it needs neither `udev` nor a netlink socket.

### 2.2 Six Audio Transport & Codec CVEs and How `npkaudio` Handles Them

| CVE / Hazard | Affected Component | Root Cause | What `npkaudio` Does About It |
| :--- | :--- | :--- | :--- |
| **`CVE-2026-157456`** *(Dec 22, 2026)* | Linux Kernel ALSA PCM (`snd_pcm_update_hw_ptr0`) | A stream whose audio-timestamp type is `SNDRV_PCM_AUDIO_TSTAMP_TYPE_DEFAULT` (`1`) never gets the driver's `get_time_info()` call, yet `update_audio_tstamp()` copies the unwritten stack variable `audio_tstamp` into the status user space reads ([CVE.org](https://www.cve.org/CVERecord?id=CVE-2026-157456)). | Only the kernel can fix the leak (`6.1.196`, `6.6.166`, `6.12.123`, `6.18.69`, `7.3.10`, `7.4`). A request type is no defense: plain `STATUS` always requests `COMPAT` (`0`), which the kernel turns into `DEFAULT` on hardware without a wall clock. `linux_alsa_pcm.npk` therefore never reads, logs, or forwards `audio_tstamp`; the master clock uses `hw_ptr`, `delay`, and `tstamp`, whose clock `TTSTAMP` sets to `CLOCK_MONOTONIC`. With `tstamp_mode = SNDRV_PCM_TSTAMP_NONE` (`0`) the kernel never enters the path at all. |
| **`CVE-2026-98314`** *(2026)* | Linux Kernel ALSA (`snd_pcm_timer_init()`) | The PCM timer is registered before `timer->private_data` is set, so a concurrent `/proc/asound/timers` read or `snd_timer_open()` + `snd_timer_start()` dereferences `NULL` ([CVE.org](https://www.cve.org/CVERecord?id=CVE-2026-98314)). | User space cannot defend against this; it needs a fixed kernel (`5.10.271`, `5.15.222`, `6.1.189`, `6.6.158`, `6.12.112`, `6.18.54`, `7.2.8`, `7.3`). `npkaudio` opens only `controlC*` and `pcmC*D*` nodes, never `/dev/snd/timer` or `/proc/asound/timers`, so it does not trigger the race itself. |
| **`CVE-2026-5674`** *(Jul 2026, CVSS 8.8)* | PipeWire `<= 1.6.8` (PulseAudio compatibility layer) | A sandboxed (Flatpak) client loads a malicious library through the Pulse layer and escapes the sandbox ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-5674)). | `npkpw_drv` speaks only the native protocol, never loads Pulse modules, runs in an unprivileged `NPKDRV03` sandbox, never sets `pipewire.*` access properties, and passes strictly sanitized ASCII app/stream names. |
| **`CVE-2026-37555`** *(2026)* | `libsndfile 1.2.2` (WAV IMA-ADPCM codec) | 32-bit `samplesperblock * blocks` integer overflow under-allocates PCM buffer -> heap OOB ([SentinelOne](https://www.sentinelone.com/vulnerability-database/cve-2026-37555/)). | `validate_wav_pcm_budget` computes `num_blocks * samples_per_block * channels * bytes_per_sample` in checked 64-bit `int64` capped by `AudioLimits.max_pcm_bytes`! |
| **`CVE-2026-137081`** *(2026)* | `libFLAC 1.5.0` | `FLAC__stream_encoder_finish()` never releases the main thread task's frame bit-writer buffer, so a reused encoder leaks at least `32 KiB` per stream ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-137081)). | Pure-Nitpick `FlacFixedEncoder` and `FlacDecoder` own no heap buffers: both work in a caller-supplied bounded `Arena` / scratch ring that is reset with the stream. |
| **`CVE-2026-137079`** *(2026)* | `libvorbis <= 1.3.7` | `_ov_getlap()` passes a negative sample count from `vorbis_synthesis_lapout()` to `memcpy()`, overflowing the stack ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-137079)). | Zero `libvorbis` C code; all window sizes, LPC orders (`1..32`), and Rice partition orders (`0..15`) are bounds-checked Nitpick integers. |
| **IEEE-754 Subnormal RT Stalls** | Naive float32 audio mixers & IIR reverbs | Exponential decay (`y[n] = a * y[n-1]`) enters `10^-38..10^-45` subnormals -> `50x–100x` x86 microcode traps & XRUN glitches ([VectorDSP](https://vector-dsp.com/blog/what-is-denormal-numbers-audio/)). | The default path is `Q2.30` fixed point with no floats. `MXCSR` cannot be set from Nitpick (section 1.1), so the optional `flt32` kernel keeps no state from one sample to the next and zeroes non-finite and tiny inputs with a range test (section 3.1 law 3). |

## 3. Real-Time DSP, Lock-Free RT Threading & Pure-Nitpick Codec Guarantees

### 3.1 The Four Iron Laws of `npkaudio`'s Real-Time Quantum Callback

Every function callable from the real-time audio thread (the quantum callback in `src/engine/audio_engine.npk`, `src/dsp/*`, and the ring operations) obeys four invariants audited in CI (`AT-AUD-06`); the compiler does not enforce them:
1. **Zero Heap Allocations or Deallocations, Zero Traps**: All voice slots (`64` default, configurable at engine creation), delay lines, polyphase FIR tables, and scratch buffers are pre-allocated by `audio_engine_create`. Retired sound buffers travel back to a non-RT janitor ring via `SpscRetireQueue` before freeing. The thread's stack is touched to its full depth once at start so no page fault lands in a quantum, and the trap rule of section 1.1 applies to every function on this path.
2. **No Locks and One Bounded Wait**: the thread makes one blocking call per quantum: a timed `FUTEX_WAIT` on the shared wake word (PipeWire), `ppoll` on the PCM descriptor (ALSA, plus `SYNC_PTR` where section 2.1.1 requires it), or `clock_nanosleep` (wall-clock null sink). It never awaits a channel, a `Mutex` or a `CondVar`. Application threads enqueue `AudioCmd` packets (`PlayBuffer`, `StopVoice`, `SetGainRamp`, `SetPan`, `SetBiquad`, `SeekStream`) over a power-of-two `SpscCmdRing` with sequentially consistent atomic indices (`write_head - read_tail <= cap`). A ring has one producer: an application whose commands come from several threads sends them through one `Channel` to the task that owns the producer side.
3. **Zero Subnormals & Zero Unclamped `NaN`/`Inf`**:
   - **`Q2.30` Fixed-Point Core (`src/dsp/fixed_q30_biquad.npk`)**: Represents `[-2.0, +2.0)` in `int32` (`1.0 == 1073741824i32`) with `int64` multiply-accumulate (`(a_q30 * x_q30 + 536870912i64) >> 30`), giving `> 180 dB` internal dynamic range, bit-exact determinism across x86_64 and ARM64 Linux, and zero IEEE-754 subnormal traps! `Q2.30` holds samples and the normalized `a1`/`a2` (`|a1| < 2`, `|a2| < 1`, saturated after rounding) but not the numerator of a boosting filter: RBJ peaking/shelf `b` coefficients reach `2 * 10^(dB/20)` (`31.7` at `+24 dB`). `b0..b2` are therefore `Q6.26` `int32` (`(b_q26 * x_q30 + 33554432i64) >> 26`) with boost capped at `+24 dB`; filter state stays `int64`, and only the output is saturated to `int32`.
   - **Optional `flt32` Kernel (`src/dsp/simd_mixer_limiter.npk`)**: a feed-forward voice summer for hosts that hand the engine float voices, off by default. It keeps no state from one sample to the next, so nothing in it can decay into subnormals, and flush-to-zero is not needed. Each input passes a range test first, `(x >= -8.0f32) && (x <= 8.0f32)` else `0.0f32`, which also zeroes `NaN` and both infinities because every comparison with `NaN` is false (no bit access is needed), and an input with magnitude below `1e-20` becomes `0.0f32` before the gain multiply. The sum is converted to `Q2.30` with saturation and goes through the same fixed-point biquads and limiter as the default path. Every recursive element (biquad state, limiter envelope, gain ramps) is fixed point.
   - **Master Limiter (`TruePeakLimiter64`, same file)**: a 64-sample lookahead limiter on the `Q2.30` master bus with a `-1 dBTP` default ceiling, peaks measured on a `4x` oversampled copy per ITU-R BS.1770 Annex 2 (its 48-tap, 4-phase FIR, in integer form).
4. **Sample-Rate Conversion Off the Real-Time Path (`src/dsp/resampler_polyphase.npk`)**: the mix runs at one rate fixed at engine creation (`48,000 Hz` by default). One-shot buffers are converted once when they are loaded; streams are converted by the feeder thread before their SPSC voice ring. The real-time thread runs at most one converter, on the stereo master bus, and only on the ALSA backend when the device refuses the mix rate (PipeWire converts for its own graph). Converting inside each of `64` voices would cost about `64 * 2 * 48,000 * 138` multiply-accumulates per second and is not done. There are three converters:
   - **`PolyphaseSrc147x160`**: exact `147 : 160` (`44,100 Hz -> 48,000 Hz`) and `160 : 147` windowed-sinc Kaiser (`beta = 10.1`, `~100 dB` stopband attenuation by `beta = 0.1102 * (A - 8.7)`; `8.5` gives only `86 dB`) polyphase FIR. With a `20 kHz` passband edge and a `22.05 kHz` stopband edge the Kaiser length estimate is about `22,000` taps in all, `138` per phase and so `138` multiply-accumulates per output sample per channel.
   - **`PolyphaseSrcAny`**: the same prototype stored as `512` phases with linear interpolation between adjacent phases, for every other pair of rates from `8,000` to `192,000 Hz` (WAV files at `22,050` or `32,000 Hz`, devices at `96,000 Hz`); when it lowers the rate the cutoff scales with the ratio.
   - **`HermiteFractionalSrc`**: 4-point Hermite with a `Q16.16` phase accumulator, for pitch-shifted one-shot voices only. It is cheap and it is not transparent: it has no band-limiting filter, so content in the top octave is attenuated and its images are suppressed by only tens of decibels. It is never used on the master bus or as a rate converter. Video is slaved to the audio clock (`PORT-VID-11`), so file playback needs no drift trimming; trimming audio to an external clock is deferred with capture.
   - The coefficient tables are computed at engine creation in integer arithmetic from `fixed_math.npk`, so `-O0` and `-O2` builds hold identical tables; their SHA-256 is a golden in `AT-AUD-11`.

### 3.2 Pure-Nitpick Sans-I/O Codecs (`WAV/RF64`, `FLAC RFC 9639`, `Ogg-Opus RFC 6716/7845`)

- **WAV & RF64 (`src/codecs/wav_rf64.npk`)**: Parses standard `RIFF`/`WAVE` and >4 GiB `RF64`/`ds64` headers, `WAVE_FORMAT_PCM` (`0x0001`, 8/16/24/32-bit), `WAVE_FORMAT_IEEE_FLOAT` (`0x0003`, 32/64-bit with non-finite scrubbing), `WAVE_FORMAT_IMA_ADPCM` (`0x0011`, checked 64-bit block budget defeating `CVE-2026-37555`), and `WAVE_FORMAT_EXTENSIBLE` (`0xFFFE` channel masks & subformat GUIDs), plus lossless WAV/RF64 writer. `validate_wav_pcm_budget` covers one decoded in-memory buffer (`<= 2 GiB`, output samples `<= 4` bytes, so 64-bit float is narrowed to 32-bit); longer `RF64` files are streamed block by block.
- **FLAC `RFC 9639` (`src/codecs/flac_rfc9639.npk`, published December 2024 — [RFC 9639](https://www.rfc-editor.org/info/rfc9639/))**:
  - Validates `"fLaC"` (`0x664C6143`), mandatory `STREAMINFO` (`34` bytes: min/max block size `16..65535`, sample rate `1..1048575 Hz`, `1..8` channels, `4..32` bits/sample, 36-bit total sample count, MD5 signature), `SEEKTABLE`, and `VORBIS_COMMENT`.
  - Decodes every frame in pure Nitpick: 15-bit sync `0b111111111111100` + blocking strategy bit (first two bytes `0xFFF8` fixed / `0xFFF9` variable; `0x3FFE` is the first 14 bits, the 15th is `0`), UTF-8-style coded frame/sample index (up to 7 bytes / 36 bits), **CRC-8 (`0x07`)** header check, `Constant` / `Verbatim` / `Fixed (order 0..4)` / `LPC (order 1..32)` subframes with **64-bit `int64` linear-predictor accumulation** (`eval_flac_lpc2_i64` .. `32`-tap generalization, immune to 32-bit overflow on 24/32-bit masters; the generalization clamps history samples to the subframe's own depth, up to 33 bits for a 32-bit side channel, where the seed clamps to 32), Coded Residual (`Rice` 4-bit & `Rice2` 5-bit parameters, partition order `0..15` accepted only when `block_size % 2^order == 0` and `block_size >> order > predictor_order`, which bounds the partition count by the block size), Mid-Side / Left-Side / Right-Side channel decorrelation (using `int64` `mid`/`side` reconstruction so 32-bit side channels (`bps + 1 = 33` bits!) never overflow), and **CRC-16 (`0x8005`)** frame footer verification! Includes a clean pure-Nitpick `Fixed`-predictor FLAC encoder for lossless recording.
  - `FlacDecoder` has two entry points: a stream reader for `.flac` files, and `flac_decode_frame` for one frame at a time, which is what Matroska (`A_FLAC`, `CodecPrivate` = `fLaC` plus the metadata blocks) and MP4 (`fLaC` sample entry with a `dfLa` box) deliver.
- **Ogg (`RFC 3533`) + Opus (`RFC 6716` / `RFC 7845`, `src/codecs/ogg_opus.npk`)**:
  - Validates 27-byte `"OggS"` page headers, segment lacing tables (`<= 255` segments, max `65,307` B/page), and Ogg CRC-32 (`0x04C11DB7` direct MSB-first).
  - Parses `OpusHead` (accepts `version <= 15` per RFC 7845 §5.1, `channels` `1..2` for family `0` and `1..8` for family `1`, `pre_skip`, `input_sample_rate`, signed `Q7.8` `output_gain` applied as $10^{\text{gain} / (20 \times 256)}$, channel mapping families `0` and `1`) and `OpusTags`.
  - Enforces RFC 7845 `48 kHz` granule math (`audible_samples = max(0, granule_pos - pre_skip)`, end-page trimming, and `3,840`-sample / `80 ms` pre-roll convergence on bisection seek) and decodes RFC 6716 (as updated by RFC 8251) TOC + SILK / CELT / Hybrid Opus packets in pure Nitpick!
  - **Size of the Opus work.** RFC 6716's normative decoder is the libopus source, and its decode side is about `15,000` lines of C before tables: the range decoder, CELT (band energies, PVQ, the inverse MDCT, the pitch post-filter), SILK (LSF and LTP decoding, synthesis, stereo unmixing, the resampler from `8`/`12`/`16 kHz` to `48 kHz`), hybrid frames, mode switching with redundancy, packet-loss concealment and multistream. This is the largest item in the repository. The plan is a port of libopus's fixed-point build (`FIXED_POINT`), structure for structure, so that `-O0` and `-O2` agree bit for bit and the RFC 8251 vectors pass under `opus_compare`; it is split over `WP-AUD-21` (framing, range decoder, CELT), `WP-AUD-29` (SILK) and `WP-AUD-30` (hybrid, switching, concealment, multistream, conformance) in `src/codecs/opus_range.npk`, `opus_celt.npk`, `opus_silk.npk` and `ogg_opus.npk`. libopus is BSD-3-Clause, so the ported files carry its copyright notice beside this repository's `Apache-2.0`.
  - `OpusDecoder` takes raw packets (`opus_decode_packet`). `OggDemuxer` is one source of them; Matroska (`A_OPUS`: `CodecPrivate` is an `OpusHead`, with `CodecDelay`, `SeekPreRoll` and `DiscardPadding` beside it) and MP4 (`Opus` sample entry with a `dOps` box, whose fields are big-endian and whose version is `0`, so it is not a byte copy of `OpusHead`) are the others. Channel mapping family `1` streams with more than two channels are downmixed to stereo.
- **Not decoded in the first release**: AAC in every profile, MP3, Vorbis, AC-3 and E-AC-3, DTS, ALAC. Nearly every MP4 from a phone, a camera or a download carries AAC-LC, so until `WP-AUD-31` lands such a file plays its picture with no sound: `audio_stream_open` returns `EAudCodecUnsupported`, the caller shows that to the user, and `npkvideo` paces the picture on the monotonic clock. `WP-AUD-31` specifies AAC-LC only (no SBR, no PS, no LTP; `1024`- and `960`-sample frames; mono and stereo, with 5.1 downmixed) in `src/codecs/aac_lc.npk`, about `4,000` lines, so the owner can promote it; HE-AAC streams would then play their AAC-LC core at half bandwidth.

## 4. Repository Layout & Frozen 13-Port Contract (`PORT-AUD-01..13`)

Aligning directly with `LICENSE`, `README.md`, `research/`, `roadmap/`, and `src/` in `shaglama/npkaudio` (`ee13f39`):

```
npkaudio/
├── LICENSE                                  # Existing Apache-2.0
├── README.md                                # Linux PipeWire + Direct ALSA + RT DSP + RFC 9639 FLAC / Opus architecture
├── nitpick.toml                             # Pure Nitpick (--extra-picky=no-wildx); links nbridge::Shm for npkpw_drv
├── driver/
│   └── npkpw_drv.c                          # < 750-LOC D-149 NPKDRV03 seccomp-filtered PipeWire companion (isolates pw_node_activation)
├── research/
│   └── NPKAUDIO-MASTER-BLUEPRINT.md         # This master blueprint
├── roadmap/
│   └── MILESTONES.md                        # Track A..F parallel execution checklist & CVE defense matrix
├── scripts/
│   ├── build.sh                             # npkc --extra-picky=no-wildx + optional npkpw_drv builder
│   ├── verify_seed.sh                       # Phase-0 seed -O0/-O2 parity + NIKOS SAFE gate
│   ├── verify_nikos_all.sh                  # NIKOS & npkprove gate across all ports
│   └── run_headless_audio_ci.sh             # Deterministic offline render, FLAC RFC 9639 MD5, SRC SNR & RT-alloc audit
├── src/
│   ├── contracts/
│   │   ├── audio_types.npk                  # PORT-AUD-01: SampleFormat, ChannelLayout, StreamConfig, AudioDeviceInfo, AudioLimits, EAud*
│   │   └── spsc_rings.npk                   # PORT-AUD-02: Wait-free SpscPcmRing, SpscCmdRing, SpscRetireQueue & AudioClockPage
│   ├── backends/
│   │   ├── pipewire_shm_client.npk          # PORT-AUD-03: Pure-Nitpick NPKDRV03 client for npkpw_drv (ring + clock page in the bridge region, futex wake, respawn)
│   │   ├── linux_alsa_pcm.npk               # PORT-AUD-04: Zero-C /dev/snd/pcmC*D* ioctl + mmap/SYNC_PTR backend (audio_tstamp never read, CVE-2026-157456; XRUN recovery)
│   │   └── offline_null_sink.npk            # PORT-AUD-05: Null sink (offline and wall-clock modes) & backend router (start-up choice, helper respawn, ALSA, null)
│   ├── dsp/
│   │   ├── fixed_math.npk                   # WP-AUD-11: Integer sin/cos, 2^x, decibel conversion & Bessel I0 (Nitpick has no math builtins beyond #sqrt)
│   │   ├── fixed_q30_biquad.npk             # PORT-AUD-06: Zero-subnormal Q2.30 mixer, gain/pan rampers & RBJ Audio-EQ-Cookbook biquads
│   │   ├── simd_mixer_limiter.npk           # PORT-AUD-07: Optional flt32 voice summer with range scrub (no MXCSR) & 64-sample Q2.30 true-peak limiter
│   │   └── resampler_polyphase.npk          # PORT-AUD-08: 147:160 Kaiser polyphase FIR, 512-phase any-ratio converter & Q16.16 4-point Hermite for pitch-shifted voices
│   ├── codecs/
│   │   ├── wav_rf64.npk                     # PORT-AUD-09: Hardened WAV/RF64 PCM/Float/IMA-ADPCM reader & writer (CVE-2026-37555 64-bit budget guard)
│   │   ├── flac_rfc9639.npk                 # PORT-AUD-10: Pure-Nitpick RFC 9639 FLAC lossless decoder (CRC-8/16, int64 LPC, 33-bit side-ch) & encoder
│   │   ├── ogg_opus.npk                     # PORT-AUD-11: RFC 3533 Ogg + RFC 7845 headers, packet framing & the OpusDecoder facade (pre_skip, Q7.8 gain, 80ms seek)
│   │   ├── opus_range.npk                   # WP-AUD-21: RFC 6716 range decoder
│   │   ├── opus_celt.npk                    # WP-AUD-21: CELT decoder (fixed point)
│   │   ├── opus_silk.npk                    # WP-AUD-29: SILK decoder & its resampler to 48 kHz (fixed point)
│   │   └── aac_lc.npk                       # PORT-AUD-13: AAC-LC decoder (WP-AUD-31, deferred)
│   └── engine/
│       ├── retire_queue.npk                 # WP-AUD-03: Lock-free SpscRetireQueue janitor ring & pre-allocated voice arena
│       ├── master_clock.npk                 # WP-AUD-04: MasterAudioClock, audible_pts_us() over AudioClockPage
│       ├── device_events.npk                # WP-AUD-24: rtkit / portal real-time request & device hot-plug events
│       ├── earcons.npk                      # WP-AUD-25: Accessibility & build/test earcon synthesizer
│       └── audio_engine.npk                 # PORT-AUD-12: AudioEngine, thread bodies, VoiceHandle, packet streams & MasterAudioClock (for npkvideo and the F3 bridge)
└── tests/
    ├── test_spsc_and_rt_noalloc.npk         # Proves wait-free SPSC ring conservation & zero heap calls across 1,000,000 quanta
    ├── test_alsa_ioctl_and_failover.npk     # Verifies LP64 ALSA struct sizes/offsets, CVE-2026-157456 audio_tstamp quarantine & backend router recovery
    ├── test_flac_rfc9639_vectors.npk        # Bit-exact MD5 verification against RFC 9639 16/24/32-bit test vectors + corrupt Rice/LPC rejection
    ├── test_codec_fuzz_quarantine.npk       # Malformed WAV/ADPCM, FLAC and Ogg/Opus corpus
    └── test_src_biquad_subnormals.npk       # SRC quality at several frequencies & flat run time across a -200 dBFS biquad decay
```

| Port ID | Module Path | Exported Contracts | Consumers |
| :--- | :--- | :--- | :--- |
| **`PORT-AUD-01`** | `src/contracts/audio_types.npk` | `SampleFormat`, `ChannelLayout`, `StreamConfig`, `AudioDeviceInfo`, `AudioLimits`, `AudioCodecKind`, `AudioTrackInfo`, `AudioBackendKind`, `EngineConfig`, `EngineStatus`, `EAud*` | All `npkaudio` modules, `npkvideo` (track descriptions), the `npkgui` F3 bridge |
| **`PORT-AUD-02`** | `src/contracts/spsc_rings.npk` | `SpscRingCounts`, `spsc_query_counts`, `SpscPcmRing`, `SpscCmdRing`, `AudioClockPage` | `PORT-AUD-03..05`, `PORT-AUD-12` |
| **`PORT-AUD-03`** | `src/backends/pipewire_shm_client.npk` | `PipeWireShmBackend` (`NPKDRV03` client for `npkpw_drv`: section 4.2 region, futex wake, respawn) | `PORT-AUD-05`, `PORT-AUD-12` |
| **`PORT-AUD-04`** | `src/backends/linux_alsa_pcm.npk` | `AlsaPcmBackend` (direct `/dev/snd/pcmC*D*` `ioctl` + `mmap`/`SYNC_PTR` + `-EPIPE` recovery) | `PORT-AUD-05`, `PORT-AUD-12` |
| **`PORT-AUD-05`** | `src/backends/offline_null_sink.npk` | `OfflineAudioSink` (offline and wall-clock modes), `AudioBackendRouter` (start-up choice; helper respawn, then ALSA, then null) | `PORT-AUD-12`, headless CI |
| **`PORT-AUD-06`** | `src/dsp/fixed_q30_biquad.npk` | `Q30Sample`, `GainRampQ30`, `StereoPannerQ30`, `BiquadQ30` (`LPF`/`HPF`/`Peaking`/`Shelf`) | `PORT-AUD-12` |
| **`PORT-AUD-07`** | `src/dsp/simd_mixer_limiter.npk` | `scrub_f32`, `mix_voices_f32x4` (optional kernel), `TruePeakLimiter64` (`Q2.30`) | `PORT-AUD-12` |
| **`PORT-AUD-08`** | `src/dsp/resampler_polyphase.npk` | `PolyphaseSrc147x160`, `PolyphaseSrcAny`, `HermiteFractionalSrc` (pitch-shifted voices) | `PORT-AUD-12` |
| **`PORT-AUD-09`** | `src/codecs/wav_rf64.npk` | `validate_wav_pcm_budget`, `WavReader`, `WavWriter` (`PCM`, `Float32`, `IMA-ADPCM`, `RF64`) | `PORT-AUD-12` |
| **`PORT-AUD-10`** | `src/codecs/flac_rfc9639.npk` | `eval_flac_lpc2_i64`, `FlacDecoder` (MD5-verified `RFC 9639`), `flac_parse_codec_private`, `flac_decode_frame`, `FlacFixedEncoder` | `PORT-AUD-12` |
| **`PORT-AUD-11`** | `src/codecs/ogg_opus.npk` | `OggDemuxer`, `OpusDecoder`, `opus_parse_head`, `opus_parse_dops`, `opus_decode_packet`, `opus_decode_lost` (`RFC 6716`/`7845`, `pre_skip`, `Q7.8` gain, `80 ms` seek) | `PORT-AUD-12` |
| **`PORT-AUD-12`** | `src/engine/audio_engine.npk` | `AudioEngine`, `audio_engine_create`, `audio_rt_thread`, `audio_feeder_thread`, `audio_control_task`, `VoiceHandle`, `StreamHandle`, `audio_stream_*`, `StreamClock`, `MasterAudioClock` (`audible_pts_us()`), `audio_engine_status` (section 4.1) | the `npkgui` F3 bridge (`PORT-F3I-02`, `PORT-F3I-04`), `noom`, `nitpick-ide` |
| **`PORT-AUD-13`** | `src/codecs/aac_lc.npk` | `aac_parse_asc`, `AacLcDecoder`, `aac_decode_frame` (deferred with `WP-AUD-31`) | `PORT-AUD-12` |

### 4.1 Signatures Other Repositories Code Against

`WP-AUD-01` and `WP-AUD-23` freeze these shapes; every function returns a `Result`. Sample buffers handed across a port are interleaved `int32` in `Q2.30` at the engine's mix rate unless a row says otherwise.

| Port | Name | Parameters | Result and Errors |
| :--- | :--- | :--- | :--- |
| `PORT-AUD-01` | `AudioCodecKind` | enum: `PcmS16Le`, `PcmS24Le`, `PcmS32Le`, `PcmF32Le`, `Flac`, `Opus`, `AacLc` | — |
| `PORT-AUD-01` | `AudioTrackInfo` | `codec`, `rate_hz: int32`, `channels: int32`, `codec_private: fixed uint8[]` (`OpusHead`, `dOps`, FLAC metadata blocks, or an `AudioSpecificConfig`), `codec_private_form` (`OggOrMatroska` or `Mp4`), `codec_delay_frames: int64`, `seek_preroll_frames: int64` | filled by a demuxer, read by `audio_stream_open` |
| `PORT-AUD-01` | `EngineConfig` | `mix_rate_hz` (`48000`), `quantum_frames` (`256`), `ring_target_quanta` (`2`), `max_voices` (`64`), `max_streams` (`4`), `backend` (`Auto`, `PipeWire`, `Alsa`, `NullWallClock`, `NullOffline`), `alsa_card`, `alsa_device`, `helper_path: Path`, `app_name: string` | — |
| `PORT-AUD-01` | `EngineStatus` | `backend: AudioBackendKind`, `rate_hz`, `quantum_frames`, `latency_frames`, `xrun_count`, `rt_grant` (`Fifo`, `Nice`, `None`), `helper_restarts` | — |
| `PORT-AUD-12` | `audio_engine_create` | `EngineConfig` | `AudioEngine` (owns the shared `wild` block; starts nothing). `EAudConfig`, `HeapOom` as an error value |
| `PORT-AUD-12` | `audio_engine_shared_addr` | `AudioEngine->` | `int64`, the one argument of the three bodies below |
| `PORT-AUD-12` | `audio_rt_thread`, `audio_feeder_thread` | `int64:shared_addr` | `thread async`, `joins` a `2 s` constant; started by the application with `drop` |
| `PORT-AUD-12` | `audio_control_task` | `int64:shared_addr` | `async`; owns the Bridge, the rtkit request, hot-plug and backend recovery |
| `PORT-AUD-12` | `audio_engine_stop` | `AudioEngine->` | sets the shared `stop` flag; the three bodies return within `100 ms` |
| `PORT-AUD-12` | `audio_engine_status` | `AudioEngine->` | `EngineStatus` |
| `PORT-AUD-12` | `audio_load_buffer` | `AudioEngine->`, `rate_hz`, `channels`, `SampleFormat`, `fixed uint8[]` | `BufferId`; converts to the mix rate now. `EAudPcmBudgetExceeded` |
| `PORT-AUD-12` | `audio_play`, `audio_stop_voice` | `AudioEngine->`, `BufferId`, `gain_q30`, `pan_q30` / `VoiceHandle` | `VoiceHandle`; `EAudNoFreeVoice`, `EAudCmdRingFull` |
| `PORT-AUD-12` | `audio_set_master_gain`, `audio_set_muted` | `AudioEngine->`, `gain_q30` / `bool` | ramped over one quantum |
| `PORT-AUD-12` | `audio_stream_open` | `AudioEngine->`, `AudioTrackInfo` | `StreamHandle`; `EAudCodecUnsupported`, `EAudCodecPrivate`, `EAudNoFreeStream` |
| `PORT-AUD-12` | `audio_stream_push_packet` | `AudioEngine->`, `StreamHandle`, `pts_us: int64`, `discard_end_frames: int64` (frames to drop from the end of this packet's output: Matroska `DiscardPadding` or the end of an MP4 edit, otherwise `0`), `fixed uint8[]` (one codec packet or PCM block, copied) | `EAudStreamQueueFull` means try again next frame; the queue holds `2 s` of packets |
| `PORT-AUD-12` | `audio_stream_end`, `audio_stream_flush`, `audio_stream_set_paused`, `audio_stream_close` | `StreamHandle` (`flush` also takes the `base_pts_us` of a seek) | `flush` drops queued and decoded audio and restarts the decoder with its pre-roll |
| `PORT-AUD-12` | `audio_stream_clock` | `AudioEngine->`, `StreamHandle` | `StreamClock { valid: bool, pts_us: int64 }`: the presentation time of the stream's sample now at the loudspeaker; `valid` is false until the first sample after open or flush is audible, and the value holds still while paused |
| `PORT-AUD-12` | `audible_pts_us` | `AudioEngine->` | `int64`: device time heard since the engine started, monotonic across backend switches |
| `PORT-AUD-10` | `flac_parse_codec_private`, `flac_decode_frame` | metadata bytes / `FlacStreamInfo->`, one frame, `int32[]` out | `FlacStreamInfo` / frames decoded; `EAudFlac*` |
| `PORT-AUD-11` | `opus_parse_head`, `opus_parse_dops` | header bytes | `OpusHeadInfo`; `EAudOpusHead` |
| `PORT-AUD-11` | `opus_decoder_init`, `opus_decode_packet`, `opus_decode_lost` | `OpusHeadInfo` / decoder, one packet, `int32[]` out at `48 kHz` | frames decoded (`120..5760`); `EAudOpusPacket` |

`npkvideo` passes `audio_stream_clock`'s `pts_us` to its sync controller as a number and imports only `PORT-AUD-01` types. The feeder between a demuxer and `audio_stream_push_packet` is `WP-F3I-02` in `npkgui`.

### 4.2 The Shared Region and the Clock Page

Offsets are from `pcm_base`, a 64-byte-aligned offset inside the bridge's bulk region that `pipewire_shm_client.npk` chooses and passes to the helper in `pw_open` with the ring capacity. The first `64 KiB` of the bulk region stay free for call arguments and replies. The ALSA and null backends keep the same clock page in process memory, written by the real-time thread.

| Offset | Field | Written By | Meaning |
| :---: | :--- | :--- | :--- |
| `0` | `abi_magic: uint64` = `0x4E504B4155443031` (`"NPKAUD01"`) | client, before `pw_open` | the helper refuses any other value |
| `8` | `ring_cap_frames: uint32`, `channels: uint32` | client | capacity is a power of two, `1024..65536`; channels is `2` |
| `16` | `rate_hz: uint32`, `reserved: uint32` | client | the mix rate the stream is declared at |
| `64` | `write_head: int64` (atomic) | real-time thread | frames ever written to the ring |
| `128` | `read_tail: int64` (atomic) | helper `on_process` | frames ever consumed |
| `192` | `wake_seq: uint32` (atomic) | helper | incremented, then `FUTEX_WAKE`, once per `on_process` |
| `196` | `helper_state: uint32` (atomic) | helper | `0` connecting, `1` streaming, `2` paused, `3` error |
| `256` | `clock_seq: uint64` (atomic) | helper | odd while the five fields below are being written |
| `264` | `snap_mono_ns: int64` | helper | `CLOCK_MONOTONIC` time of the snapshot (`pw_time.now`) |
| `272` | `written_frames: int64` | helper | frames handed to the graph or device up to the snapshot |
| `280` | `hw_delay_frames: int64` | helper | frames between that hand-off and the loudspeaker (`pw_time.delay` in frames plus what the stream still buffers) |
| `288` | `quantum_frames: int32`, `rate_hz: int32` | helper | the graph's quantum and the rate the counts are in |
| `296` | `xrun_count: int64` | helper | quanta in which the ring could not supply every frame |
| `4096` | ring data | real-time thread | `ring_cap_frames * channels * 4` bytes, interleaved `S32_LE` |

A reader loads `clock_seq`, loads the five fields, loads `clock_seq` again, and retries up to four times while the two differ or are odd; after that it keeps its previous snapshot. A snapshot is untrusted input: a rate outside `8,000..384,000`, a delay above ten seconds, a `snap_mono_ns` more than one second ahead of `mono_now()`, or `written_frames` behind the previous snapshot is discarded and counted, never trapped on.

`MasterAudioClock` interpolates between snapshots, because `written_frames - hw_delay_frames` alone moves in steps of one quantum (`21.3 ms` on a default PipeWire graph), which is too coarse to pace video: `audible_frames(now) = written_frames - hw_delay_frames + (now - snap_mono_ns) * rate_hz / 1,000,000,000`, clamped below by the last value returned and above by `written_frames`. On a backend switch the engine adds the last value of the old backend to the new backend's count, so the clock neither jumps nor runs backwards. A stream's clock is its own mixed-frame count minus what is still in the pipeline: `stream_heard = stream_frames_mixed - (mixer_frames_produced - audible_frames(now))`, converted with the seed's exact division and added to the stream's `base_pts_us`.

## 5. Parallel 31-Work-Package Execution Matrix (`WP-AUD-01..31`, 6 Concurrent Tracks)

- **Track A (`WP-AUD-01..04`) — Contracts, Wait-Free SPSC Rings & Monotonic Master Clock**
- **Track B (`WP-AUD-05..10`) — Linux PipeWire `NPKDRV03` Companion & Direct Kernel ALSA PCM `ioctl` Backend**
- **Track C (`WP-AUD-11..15`) — `fixed_math`, `Q2.30` Mixer and Biquads, Optional `flt32` Summer, Sample-Rate Converters & True-Peak Limiter**
- **Track D (`WP-AUD-16..22`, `WP-AUD-29..31`) — Pure-Nitpick Sans-I/O Codecs (`WAV/RF64`, `FLAC RFC 9639`, `Ogg-Opus RFC 6716/7845`; AAC-LC deferred)**
- **Track E (`WP-AUD-23..25`) — High-Level `AudioEngine`, Packet Streams, Real-Time Priority & Device Events**
- **Track F (`WP-AUD-26..28`) — NIKOS / `npkprove` Soundness Proofs, 2026 CVE Corpus & Offline Golden CI**

A WP writes only the files its row names, plus a unit test of its own at `tests/unit/<WP ID>.npk`. Where rows share a file (`part 1`, `part 2`, ...), each part depends on the one before it, so two of them never run at the same time.

| WP ID | Track | Work Package Title | Exclusive Writable File(s) | Primary Deliverables | Prerequisites | Verification Gate |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **`WP-AUD-01`** | A | Skeleton Init & `PORT-AUD-01` Audio Contracts | `nitpick.toml`, `scripts/build.sh`, `scripts/verify_seed.sh`, `src/contracts/audio_types.npk` | `nitpick.toml`, `src/contracts/audio_types.npk` (`SampleFormat`, `ChannelLayout`, `StreamConfig`, `AudioLimits`, `EAud*`, and the `PORT-AUD-01` types of section 4.1) | Repo `ee13f39` | `AT-AUD-01` |
| **`WP-AUD-02`** | A | `SpscPcmRing` & `SpscCmdRing` (`PORT-AUD-02`) | `src/contracts/spsc_rings.npk` | Power-of-two SPSC sample & command rings over a `wild` block or the bridge region, indices through `atomic_from_ptr` (sequentially consistent), `spsc_query_counts` on every read of the peer's index, `0` locks/allocs, the section 4.2 layout as constants | `WP-AUD-01` | `AT-AUD-02`, `AT-AUD-06` |
| **`WP-AUD-03`** | A | Lock-Free `SpscRetireQueue` & Pre-Allocated Voice Arena | `src/engine/retire_queue.npk` | Non-RT janitor ring retiring finished sample buffers off the RT callback thread | `WP-AUD-02` | `AT-AUD-06` |
| **`WP-AUD-04`** | A | `AudioClockPage`, Interpolated `MasterAudioClock` & `audible_pts_us` | `src/engine/master_clock.npk` | Sequence-counted snapshot read with validation (section 4.2), interpolation between snapshots clamped to be monotonic and never ahead of `written_frames`, continuity across backend switches, per-stream `StreamClock`, exact microsecond conversion (`whole_sec * 1e6 + rem * 1e6 / sr`) | `WP-AUD-02` | `AT-AUD-03` |
| **`WP-AUD-05`** | B | `npkpw_drv.c` `D-149` `NPKDRV03` PipeWire Helper | `driver/npkpw_drv.c` | `C11` `libpipewire-0.3` process, budget `< 750` LOC: methods `pw_open(uint8[],uint8[],uint8[],int64,int64)` (runtime dir, remote, application name, `pcm_base`, ring capacity), `pw_start`, `pw_set_paused(int64)`, `pw_list_sinks(uint8[])`, `pw_set_target(int64)`, `pw_close`; one `S32_LE` stereo playback `pw_stream` on a `pw_thread_loop`; `on_process` pulls from the ring, writes the clock page from `pw_stream_get_time_n` and wakes the futex word; fixed property keys only (no `pipewire.*` access keys, names sanitised to printable ASCII); a `seccomp-bpf` deny filter installed after the stream first reaches `PAUSED` (`execve`, `execveat`, `ptrace`, `process_vm_*`, `socket` with a domain other than `AF_UNIX`, `mount`, `bpf`, `kexec_*`, module loading, each answered `EPERM`): an allow-list would break on the next libpipewire release | `WP-AUD-02` | `AT-AUD-04` |
| **`WP-AUD-06`** | B | Pure-Nitpick `PipeWireShmBackend` (`PORT-AUD-03`) | `src/backends/pipewire_shm_client.npk` | `spawn_driver` with a bulk region sized for the ring, section 4.2 header, the six driver methods, device list, fault detection (bridge errors, `helper_state`, a stalled `wake_seq`), reap only after the real-time thread acknowledges `backend_gen`, respawn with the stated back-off | `WP-AUD-05` | `AT-AUD-04` |
| **`WP-AUD-07`** | B | Linux Kernel ALSA `/dev/snd` Enumerator & `HW_REFINE`/`HW_PARAMS` | `src/backends/linux_alsa_pcm.npk` (part 1) | Pure-`sys()` enumeration through `controlC*` (`CARD_INFO`, `PCM_NEXT_DEVICE`, `PCM_INFO`), non-blocking open with `EBUSY`/`EACCES` mapped to typed errors, and the `608`-byte `snd_pcm_hw_params` negotiation order of section 2.1.1 (`0xC2604110/11`) | `WP-AUD-01` | `AT-AUD-05` |
| **`WP-AUD-08`** | B | Linux ALSA `SW_PARAMS`, `mmap` / `SYNC_PTR` & `CVE-2026-157456` Guard (`PORT-AUD-04`) | `src/backends/linux_alsa_pcm.npk` (part 2) | `136`-byte `SW_PARAMS` (`0xC0884113`), `DATA`/`STATUS`/`CONTROL` `mmap` + `SYNC_PTR` (`0xC0884123`, always when `SNDRV_PCM_INFO_SYNC_APPLPTR` is set), explicit `START` after the first fill, `ppoll` wake, device-edge conversion (format with TPDF dither to 16-bit, channel count, master SRC), `audio_tstamp` never read | `WP-AUD-07`, `WP-AUD-14` | `AT-AUD-05`, `AT-AUD-07` |
| **`WP-AUD-09`** | B | ALSA `-EPIPE` / `-ESTRPIPE` / `-ENODEV` Recovery & `WRITEI` Fallback | `src/backends/linux_alsa_pcm.npk` (part 3) | `PREPARE` (`0x00004140`) recovery on underrun, `RESUME` (`0x00004147`) then `PREPARE` after suspend, unplug detection handed to the router, `24`-byte `snd_xferi` `WRITEI_FRAMES` path when `mmap` is unavailable | `WP-AUD-08` | `AT-AUD-05` |
| **`WP-AUD-10`** | B | `OfflineAudioSink` & `AudioBackendRouter` (`PORT-AUD-05`) | `src/backends/offline_null_sink.npk`, `tests/test_alsa_ioctl_and_failover.npk` | Null sink in offline and wall-clock modes; router: start-up choice, switch of the real-time thread to wall-clock pacing when the wake stops, helper respawn, ALSA attempt, clock continuity and `AudioBackendKind` reporting | `WP-AUD-06`, `WP-AUD-09` | `AT-AUD-08` |
| **`WP-AUD-11`** | C | `fixed_math`, `Q2.30` Gain/Pan Rampers & `int64` Accumulator (`PORT-AUD-06`) | `src/dsp/fixed_math.npk`, `src/dsp/fixed_q30_biquad.npk` (part 1) | Integer `sin`/`cos` (error `<= 2^-28`), `2^x`, decibel-to-linear and Bessel `I0`; click-free linear/exponential gain envelopes, constant-power panner, `0` floats, saturating and trap-free | `WP-AUD-01` | `AT-AUD-09` |
| **`WP-AUD-12`** | C | `Q2.30` RBJ Audio-EQ-Cookbook Biquad Filter Bank | `src/dsp/fixed_q30_biquad.npk` (part 2) | Zero-subnormal `LPF`, `HPF`, `BPF`, `Notch`, `Peaking`, `LowShelf`, `HighShelf` (`Direct Form II Transposed`, `Q2.30` `a` / `Q6.26` `b` coefficients, `int64` state) | `WP-AUD-11` | `AT-AUD-09` |
| **`WP-AUD-13`** | C | Optional `flt32` Voice Summer & Input Scrub (`PORT-AUD-07`) | `src/dsp/simd_mixer_limiter.npk` (part 1) | Stateless feed-forward summer (a plain loop, `simd<flt32, 4>` only if measured faster), `scrub_f32` range test that zeroes `NaN`, infinities and magnitudes below `1e-20`, saturating conversion to `Q2.30`; no `MXCSR` | `WP-AUD-02` | `AT-AUD-09`, `AT-AUD-10` |
| **`WP-AUD-14`** | C | `PolyphaseSrc147x160`, `PolyphaseSrcAny` & `HermiteFractionalSrc` (`PORT-AUD-08`) | `src/dsp/resampler_polyphase.npk` | Kaiser-windowed `44.1 <-> 48 kHz` polyphase FIR, the 512-phase any-ratio converter for `8..192 kHz`, tables built in integer arithmetic at creation, and the `Q16.16` 4-point Hermite for pitch-shifted voices | `WP-AUD-11` | `AT-AUD-11` |
| **`WP-AUD-15`** | C | 64-Sample Lookahead `TruePeakLimiter64` | `src/dsp/simd_mixer_limiter.npk` (part 2) | Click-free `Q2.30` master bus ceiling limiter (`-1 dBTP` default, BS.1770 Annex 2 `4x` peak estimate, fixed-point envelope with smooth release) | `WP-AUD-13` | `AT-AUD-10` |
| **`WP-AUD-16`** | D | Hardened WAV / RF64 Reader & Writer (`PORT-AUD-09`) | `src/codecs/wav_rf64.npk` | `RIFF`/`RF64`/`ds64`, 8/16/24/32-bit PCM, scrubbed Float32, `EXTENSIBLE`, & `CVE-2026-37555` IMA-ADPCM guard | `WP-AUD-01` | `AT-AUD-12` |
| **`WP-AUD-17`** | D | `RFC 9639` FLAC Metadata, Sync, UTF-8 Index & CRC-8/CRC-16 Engine | `src/codecs/flac_rfc9639.npk` (part 1) | `"fLaC"`, `STREAMINFO` (34B), `SEEKTABLE`, 15-bit frame sync (`0xFFF8`/`0xFFF9`), CRC-8 (`0x07`) & CRC-16 (`0x8005`) tables | `WP-AUD-01` | `AT-AUD-13` |
| **`WP-AUD-18`** | D | `RFC 9639` FLAC Subframe, `int64` LPC (`1..32`) & Rice/Rice2 Decoder | `src/codecs/flac_rfc9639.npk` (part 2) | Constant/Verbatim/Fixed(`0..4`)/LPC(`1..32`) checked `int64` predictor, partition order `0..15` bounded by block size, 33-bit stereo decorrelation | `WP-AUD-17` | `AT-AUD-14` |
| **`WP-AUD-19`** | D | `RFC 9639` FLAC MD5 Verifier, Sample-Exact Seek & `FlacFixedEncoder` (`PORT-AUD-10`) | `src/codecs/flac_rfc9639.npk` (part 3), `tests/test_flac_rfc9639_vectors.npk` | Running decoded-PCM MD5 check against `STREAMINFO` + `SEEKTABLE` binary search + lossless Fixed(`0..4`) encoder | `WP-AUD-18` | `AT-AUD-14`, `AT-AUD-15` |
| **`WP-AUD-20`** | D | `RFC 3533` Ogg Framing, Page CRC-32 & `RFC 7845` `OpusHead`/`OpusTags` | `src/codecs/ogg_opus.npk` (part 1) | `"OggS"` 27B page parser, segment lacing (`<= 65,307` B), `0x04C11DB7` CRC-32, `pre_skip` & `Q7.8` gain | `WP-AUD-01` | `AT-AUD-16` |
| **`WP-AUD-21`** | D | `RFC 6716` Opus Packet Framing, Range Decoder & CELT Decoder | `src/codecs/ogg_opus.npk` (part 2), `src/codecs/opus_range.npk`, `src/codecs/opus_celt.npk` | TOC and frame packing (codes `0..3`, padding, at most `120 ms`), the range decoder with its final-range value, and the fixed-point CELT decoder for every CELT-only configuration (`2.5..20 ms`, NB to FB, mono and stereo) | `WP-AUD-20` | `AT-AUD-17` (a) |
| **`WP-AUD-22`** | D | Codec Adversarial Fuzz & Truncated-Stream Quarantine Suite | `tests/test_codec_fuzz_quarantine.npk` | Malformed WAV/ADPCM, forged FLAC LPC/Rice, corrupt Ogg granule/lacing and mutated Opus packets (`0` traps, `0` leaks) | `WP-AUD-16`, `WP-AUD-19`, `WP-AUD-30` | `AT-AUD-18` |
| **`WP-AUD-23`** | E | `AudioEngine`, Thread Bodies, Voices & Packet Streams (`PORT-AUD-12`) | `src/engine/audio_engine.npk`, `tests/test_spsc_and_rt_noalloc.npk` | `audio_engine_create`, `audio_rt_thread` (quantum callback: command drain, voice mix, master biquad, limiter, ring write), `audio_feeder_thread` (packet queue -> decoder -> SRC -> SPSC voice ring, also file-backed streams), `audio_control_task`, the section 4.1 calls, downmix to stereo, gapless hand-over between streams | `WP-AUD-03`, `WP-AUD-04`, `WP-AUD-10`, `WP-AUD-12`, `WP-AUD-14`, `WP-AUD-15`, `WP-AUD-16`, `WP-AUD-19`, `WP-AUD-30` | `AT-AUD-19` |
| **`WP-AUD-24`** | E | Real-Time Priority Request & Device Hot-Plug Events | `src/engine/device_events.npk` | The section 1.1 priority ladder (direct `sched_setscheduler`, rtkit over `npkbus` with `RLIMIT_RTTIME`, portal `Realtime`, nice level, none) reported in `EngineStatus`; `inotify` on `/dev/snd` for ALSA; sink list and default-sink changes from the helper for PipeWire (an unpinned stream follows the default sink without help); voice and stream handles survive every switch | `WP-AUD-23` | `AT-AUD-20` |
| **`WP-AUD-25`** | E | `npkgui` Accessibility Earcons & `nitpick-ide` Build/Test Notification Cues | `src/engine/earcons.npk` | Earcon synthesizer (fixed-point sine and decay envelopes from `fixed_math`) whose cue enters the mix in the quantum after its command is enqueued, with master volume/mute preferences | `WP-AUD-23` | `AT-AUD-20` |
| **`WP-AUD-26`** | F | NIKOS & `npkprove` Formal Soundness Gate Across All Ports | `scripts/verify_nikos_all.sh` | `SROA -> ikos-pp -> ikos-analyzer` `0` errors / `0` warnings across `src/contracts`, `dsp`, `codecs`, `backends`, and `npkc --obligations` discharged for the trap-free set of section 1.1 | `WP-AUD-01..25`, `WP-AUD-29`, `WP-AUD-30` | `AT-AUD-21` |
| **`WP-AUD-27`** | F | `-O0` vs `-O2` Deterministic Offline Render & Subnormal CPU Benchmark | `tests/test_src_biquad_subnormals.npk` | Proves bit-exact `-O0 == -O2` `Q2.30` WAV/FLAC output & flat CPU time across `-200 dBFS` IIR decay | `WP-AUD-26` | `AT-AUD-09`, `AT-AUD-22` |
| **`WP-AUD-28`** | F | Release Packaging, API Guide & `run_headless_audio_ci.sh` Gate | `README.md`, `roadmap/MILESTONES.md`, `scripts/run_headless_audio_ci.sh` | Complete `README.md`, `roadmap/MILESTONES.md`, and 1-command headless Linux CI runner | `WP-AUD-27` | `AT-AUD-22` |
| **`WP-AUD-29`** | D | `RFC 6716` SILK Decoder & Its Resampler | `src/codecs/opus_silk.npk` | Fixed-point SILK decoder: frame and LBRR headers, LSF/NLSF and LTP decoding, excitation, synthesis filters, stereo unmixing, and the SILK resampler from `8`, `12` and `16 kHz` to `48 kHz` | `WP-AUD-21` | `AT-AUD-17` (b) |
| **`WP-AUD-30`** | D | Opus Hybrid Frames, Mode Switching, Concealment, Multistream & Conformance (`PORT-AUD-11`) | `src/codecs/ogg_opus.npk` (part 3) | Hybrid combiner, transitions with redundancy (RFC 6716 section 4.5), packet-loss concealment and `opus_decode_lost`, channel mapping family `1` with stereo downmix, `OpusHead`/`dOps` output gain, `80 ms` pre-roll seek, the `OpusDecoder` facade | `WP-AUD-29` | `AT-AUD-16`, `AT-AUD-17` (c) |
| **`WP-AUD-31`** | D | AAC-LC Decoder (`PORT-AUD-13`; deferred to the second release unless promoted) | `src/codecs/aac_lc.npk` | `AudioSpecificConfig` parse (object type `2`; SBR and PS signalled streams decode their LC core), raw data blocks: Huffman codebooks `1..11` and scale factors, inverse quantisation, M/S, intensity, PNS, TNS, pulse data, `2048`/`256` IMDCT with sine and KBD windows and block switching, `960`-sample variant, 5.1 to stereo downmix; fixed point | `WP-AUD-01`, `WP-AUD-11` | `AT-AUD-23` |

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

## 7. 23 Measurable Acceptance Gates (`AT-AUD-01..23`)

Gates that need a sound server, a sound card or a tracer say how they are skipped; a skip is printed by `run_headless_audio_ci.sh` and never counted as a pass. Timing gates are stated against a baseline measured in the same run on the same machine.

1. **`AT-AUD-01` (Strict Picky Compilation)**: `100%` of `src/` and `tests/` compile under `npkc --extra-picky=no-wildx` with zero `DEF-235` reserved identifiers and zero in-process C `.so` dependencies; a source scan finds `wild` only in `src/contracts/spsc_rings.npk`, `src/backends/*`, `src/engine/audio_engine.npk` and `src/engine/master_clock.npk`.
2. **`AT-AUD-02` (SPSC Conservation Across Two Threads)**: A producer and a consumer, each a `thread async` body, move `10,000,000` counter-patterned frames through `SpscPcmRing` and `1,000,000` commands through `SpscCmdRing`; every item arrives once, in order and untorn, and `readable_frames + writable_frames == cap_frames` holds at every sample either side takes. For each of a table of forged peer indices (`tail > head`, `head - tail > cap`, negative values) the ring returns `EAudRingCorrupt` and does not trap.
3. **`AT-AUD-03` (Monotonic Master Clock Accuracy)**: `audible_pts_us` matches exact analytical `int128` microsecond time within `<= 1 us` across `10` simulated hours at `44,100 Hz`, `48,000 Hz`, `96,000 Hz`, and `192,000 Hz` without 64-bit multiplication overflow; across `1,000,000` randomised snapshot and reader interleavings, including odd `clock_seq` reads, forged snapshots and three backend switches, the interpolated clock never decreases and never exceeds `written_frames`.
4. **`AT-AUD-04` (`npkpw_drv` `D-149` PipeWire Isolation)**: Against a private PipeWire daemon that the CI script starts in a temporary `XDG_RUNTIME_DIR` with a null sink: `shm_seal_holds` is true for the bridge region; a `10 s` tone plays with `xrun_count == 0`; over `10,000` quanta the time from a `wake_seq` change to the matching `write_head` advance has a median `<= 1 ms` and a 99th percentile `<= one quantum`; an application name containing control bytes and the text `pipewire.client.access=unrestricted` appears in `pw-dump` only as a sanitised `application.name`, and the node carries no key the helper's fixed list lacks. Skipped when no `pipewire` binary is installed.
5. **`AT-AUD-05` (Direct Linux ALSA UAPI Parity)**: `linux_alsa_pcm.npk`'s constants equal LP64 `sizeof(snd_pcm_hw_params) == 608`, `sizeof(snd_pcm_sw_params) == 136`, `sizeof(snd_pcm_status) == 152` and every request code of section 2.1 (always run). Against a scripted descriptor table the state machine handles a format-refusing `HW_REFINE`, `-EBUSY` on open, `-EPIPE`, `-ESTRPIPE` with `RESUME` returning `-EAGAIN` then `-ENOSYS`, `SNDRV_PCM_INFO_SYNC_APPLPTR`, and `-ENODEV` (always run). Against `snd-aloop` or a hardware card it negotiates playback, plays `10 s`, and recovers from an injected `-EPIPE` via `SNDRV_PCM_IOCTL_PREPARE` (`0x00004140`); this part is skipped when `/dev/snd` has no playback node the runner may open.
6. **`AT-AUD-06` (Real-Time Path Audit)**: (a) Static, always run: in the `-O2` IR the call graph rooted at the quantum callback reaches no allocator symbol, no lock or channel operation, and no `sys` call other than the one wait per backend and `SYNC_PTR`/`WRITEI_FRAMES` on ALSA. (b) Dynamic, on the offline sink: `wild_live_count()` is unchanged across `1,000,000` quanta with `64` voices and `4` streams active. (c) Where the runner permits `strace`, `strace -f -e trace=%memory,futex,brk` over `100,000` wall-clock quanta shows for the real-time thread's id only the one timed wait per quantum; skipped otherwise.
7. **`AT-AUD-07` (`CVE-2026-157456` Kernel Infoleak Defense)**: Every `SNDRV_PCM_IOCTL_STATUS` (`0x80984120`) call passes a zeroed `152`-byte `snd_pcm_status`; no code path reads, logs, stores, or forwards `audio_tstamp_data` (offset `92`) or `audio_tstamp` (offset `96`); and `SNDRV_PCM_IOCTL_TTSTAMP` (`0x40044103`) selects `SNDRV_PCM_TSTAMP_TYPE_MONOTONIC` (`1`) before the first `tstamp` is used.
8. **`AT-AUD-08` (Helper Loss and Backend Recovery)**: Sending `SIGKILL` to `npkpw_drv` mid-stream produces `0` application crash; `audible_pts_us` keeps increasing with no step larger than two quanta; `EngineStatus.backend` reads `NullWallClock` within `100 ms`; and with the private PipeWire daemon still running the helper is respawned and `backend` reads `PipeWire` again within `2 s`, with every voice and stream handle still valid. With the helper binary removed before the kill, the engine stays on `NullWallClock`, or on `Alsa` where a free playback node exists, and reports it. The PipeWire parts are skipped as in `AT-AUD-04`; the null-sink parts always run with a stub helper that exits on command.
9. **`AT-AUD-09` (No Subnormal Slow-Down & `-O0 == -O2` Fixed-Point Determinism)**: A `-12 dBFS` impulse followed by `10` seconds of silence goes through a high-Q `BiquadQ30` chain and, separately, through the `flt32` summer with a gain ramp decaying to `-400 dB`. In each case the median time per block over the last second is within `10%` of the median over the first second (both measured in the same run, `1,024`-frame blocks), and the `Q2.30` outputs match bit-for-bit between `-O0` and `-O2`.
10. **`AT-AUD-10` (`NaN`/`Inf` Scrubbing & True-Peak Limiting)**: `NaN`, `+Inf`, `-Inf` and `+24 dBFS` inputs to `mix_voices_f32x4`, and `+24 dBFS` on the `Q2.30` master bus, produce finite output whose `4x` oversampled peak stays at or below the ceiling; a `997 Hz` sine at `-6 dBFS`, below the threshold, leaves the limiter with THD+N `<= 0.1%`.
11. **`AT-AUD-11` (Sample-Rate Converter Quality)**: Measured on the engine's 32-bit samples, not after truncation to 16 bits: sines at `997 Hz`, `10 kHz` and `19 kHz`, `-3 dBFS`, resampled `44,100 -> 48,000 -> 44,100 Hz` through `PolyphaseSrc147x160` reach `>= 96.0 dB` SINAD with `< 0.02 dB` passband ripple (`20 Hz..20 kHz`); the same tones through `PolyphaseSrcAny` for `22,050 -> 48,000`, `32,000 -> 48,000`, `48,000 -> 96,000` and `96,000 -> 48,000 Hz` reach `>= 90 dB`; `HermiteFractionalSrc` at a `+2` semitone shift reaches `>= 50 dB` at `997 Hz` (its top-octave figure is recorded, not gated). The table SHA-256 values equal their goldens at `-O0` and `-O2`.
12. **`AT-AUD-12` (`CVE-2026-37555` WAV/RF64/ADPCM Budget Proof)**: Forged WAV IMA-ADPCM headers with `num_blocks * samples_per_block > 2^31` are rejected deterministically with `EAudPcmBudgetExceeded` prior to buffer allocation; valid 8/16/24/32-bit PCM, Float32, and RF64 round-trip losslessly.
13. **`AT-AUD-13` (`RFC 9639` FLAC Frame & CRC Integrity)**: Corrupting any single bit after the sync code in a FLAC frame header or in a subframe makes the frame fail with `EAudFlacHeaderCrc8Mismatch` (`0x07`), `EAudFlacFooterCrc16Mismatch` (`0x8005`), or an earlier typed error for a reserved value; a corrupted sync code is not accepted as a frame.
14. **`AT-AUD-14` (`RFC 9639` FLAC 16/24/32-Bit Bit-Exact MD5 Parity)**: Pure-Nitpick `FlacDecoder` decodes the IETF `flac-test-files` `subset/` set, `uncommon/05` (32-bit), and `uncommon/09` (Rice partition order 15), plus project-generated 32-bit Mid-Side LPC-32 streams requiring 33-bit side reconstruction and 64-bit LPC accumulators, with **100% matching `STREAMINFO` MD5 digests**.
15. **`AT-AUD-15` (FLAC Lossless Round-Trip)**: Encoding PCM via `FlacFixedEncoder` and decoding via `FlacDecoder` reproduces the input samples bit-for-bit (`0` LSB error).
16. **`AT-AUD-16` (`RFC 3533` / `RFC 7845` Ogg-Opus Header, `pre_skip` & Gain)**: `OggDemuxer` rejects corrupt Ogg CRC-32 pages, trims exact `pre_skip` samples at `48 kHz`, and applies `OpusHead` `Q7.8` output gain within `0.005 dB`.
17. **`AT-AUD-17` (`RFC 6716` Opus Conformance & `80 ms` Seek Convergence)**: In three stages against the RFC 8251 test vectors, comparing with `opus_compare` (built from the RFC's C source as a CI-only tool, or its port) and checking the reference decoder's final range-coder state for every packet (RFC 6716 §6): (a) after `WP-AUD-21`, every CELT-only packet (TOC configurations `16..31`) in the twelve vectors decodes to the reference's final range value, and any vector made only of such packets passes `opus_compare`; (b) after `WP-AUD-29`, the same for SILK-only packets (configurations `0..11`); (c) all twelve vectors pass in mono and stereo output after `WP-AUD-30`, and decoding converges after a `3,840`-sample (`80 ms`) pre-roll seek.
18. **`AT-AUD-18` (Zero-Panic Adversarial Codec Fuzz Gate)**: `100,000` mutated WAV, RF64, FLAC, and Ogg-Opus inputs produce `0` `failsafe` traps, `0` OOB reads, and `0` leaked arena bytes; a reused `FlacFixedEncoder` leaks nothing across `10,000` streams (`CVE-2026-137081` class).
19. **`AT-AUD-19` (Gapless Streaming & 64-Voice Polyphony)**: On the offline sink, `AudioEngine` plays a FLAC track and an Opus track back to back with no inserted or lost sample at the join, fed both from files and as bare packets through `audio_stream_push_packet` (FLAC frames, Opus packets with an `OpusHead` and with a `dOps`), beside `64` active one-shot voices; `audio_stream_clock` stays within one sample of the analytical value and is `valid == false` between a flush and the first audible sample. The mean time of the quantum callback (`48 kHz`, `256` frames, `64` voices, `2` streams, master biquad and limiter) is at most `8` times the time of a reference loop in the same test that multiplies and sums `64 * 256 * 2` `int32` samples, and its 99.9th percentile is at most `25%` of the quantum's duration.
20. **`AT-AUD-20` (Real-Time Priority, Hot-Plug & Earcons)**: Against a scripted `RealtimeKit1` peer on a private bus, the control task sets `RLIMIT_RTTIME` no higher than the advertised `RTTimeUSecMax` before it calls `MakeThreadRealtimeWithPID`, and `EngineStatus.rt_grant` reads `Fifo`, `Nice` or `None` for a peer that grants, refuses real-time, or is absent, with playback continuing in all three (skipped when no bus daemon is installed). A node created and removed in a watched directory standing in for `/dev/snd`, and a scripted default-sink change from a stub helper, each produce one device event without dropping a voice or stream handle. An earcon enqueued during quantum `n` is audible in the output of quantum `n + 1` on the offline sink.
21. **`AT-AUD-21` (NIKOS and Obligation Gate)**: `ikos-analyzer` reports **`0` errors and `0` warnings (`SAFE`)** across `npkaudio_seed.npk` (`48` checks) and all pure DSP/codec/ring modules, and every obligation `npkc --obligations` emits for `src/contracts/spsc_rings.npk`, `src/dsp/*` and the quantum callback is discharged by Z3 (the trap-free set of section 1.1).
22. **`AT-AUD-22` (Headless Linux CI Reproducibility)**: `scripts/run_headless_audio_ci.sh` passes end-to-end in a Linux container with no audio hardware, printing each skipped part, in under `45` seconds on a 4-core x86-64 runner; the runner's CPU model and the measured time are recorded in `roadmap/MILESTONES.md` and re-recorded when the runner changes.
23. **`AT-AUD-23` (AAC-LC Decode, Deferred With `WP-AUD-31`)**: `AacLcDecoder` decodes the ISO/IEC 14496-26 AAC-LC conformance streams the project lists (`44.1` and `48 kHz`, mono, stereo and 5.1, long and short blocks, TNS, PNS, intensity and M/S) within the standard's RMS criterion for 16-bit output against the reference waveforms, plus `10,000` mutated frames with `0` traps.

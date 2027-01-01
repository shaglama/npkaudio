Model: Neon (plan), Opus 5.6 (as built, 2026-12-31)
Date: 2026-12-27
Project: `npkaudio` (sound for Linux programs: an engine that mixes, decoders for WAV, FLAC and Opus, PipeWire and ALSA, and the clock that video follows)
Target Repository: `https://github.com/shaglama/npkaudio` (initial commit `ee13f391ae38df9947c4ae01350300885b836189`, `Apache-2.0`)
Foundation Dependencies: Nitpick's bridge (`lib/nbridge.npk`, `sdk/npkdrv.h`), `npkbus` (`PORT-BUS-08`'s connection, for real-time rights)
Mandate: `safety > correctness > performance > all else` (`100% --extra-picky=no-wildx`, no C library in the process, no floating point, a mixing thread that asks for no memory and takes no lock, files of strangers that do no harm, NIKOS `SAFE`)
Scope: `31` Work Packages (`WP-AUD-01..31`; `WP-AUD-31` deferred), `13` Ports, `23` Acceptance Gates

# `npkaudio` Master Architecture & Parallel Implementation Blueprint

This document describes what was built. Section 3.11 lists where that is not what was planned, and why. Where another repository names something of the plan, section 4 says what it is called now.

## 1. Role

`npkaudio` is what a Nitpick program makes sound with: short sounds of a user interface, music, the sound of a film. It says which sample is heard at this moment, and `npkvideo` shows its pictures by that.

What it is:

1. **An engine.** 64 short sounds and 4 streams, mixed in stereo at one rate, with a limiter at the end. Three threads belong to it, which the application starts in a block of its own.
2. **Decoders** for WAV, FLAC and Opus, in Ogg files or as bare packets of a demuxer. They take bytes and give samples, and know nothing of files, threads or time.
3. **Two ways to the loudspeakers**: PipeWire through a helper, a small program in C that links its library and may crash; and ALSA's devices by calls to the kernel, on machines without a sound server. A third way is nobody, for whom time passes all the same.
4. **A clock** for each stream, and one for the engine, that never goes back.

What it is not:

- **No C library is in the process.** `libpipewire-0.3` is in the helper's. Nothing of `alsa-lib`, `libsndfile`, `libFLAC` or `libopus` is used outside of the tests.
- **It doesn't record**, for nobody in the stack does. It has no effects but filters. It doesn't speak MPRIS; that is `npkbus`'s.
- **It doesn't decode** MP3, Vorbis, AC-3 or ALAC, and AAC not yet (`WP-AUD-31`).

## 2. What Surrounds It

### 2.1 ALSA, as the kernel has it

Measured with `<sound/asound.h>` of Linux 7.0 on x86-64, and used by `linux_alsa_pcm.npk` without a header:

| Request | Number | Bytes | For |
| :--- | :--- | :--- | :--- |
| `SNDRV_PCM_IOCTL_HW_REFINE`, `HW_PARAMS` | `0xC2604110`, `0xC2604111` | 608 | what the device can, and what it should |
| `SNDRV_PCM_IOCTL_SW_PARAMS` | `0xC0884113` | 136 | when it wakes, begins and stops |
| `SNDRV_PCM_IOCTL_STATUS`, `DELAY` | `0x80984120`, `0x80084121` | 152, 8 | its state, and how much is waiting |
| `SNDRV_PCM_IOCTL_PREPARE`, `DROP`, `RESUME` | `0x4140`, `0x4143`, `0x4147` | 0 | before the beginning and after an underrun, at the end, after the machine slept |
| `SNDRV_PCM_IOCTL_WRITEI_FRAMES` | `0x40184150` | 24 | samples |
| `SNDRV_CTL_IOCTL_CARD_INFO`, `PCM_NEXT_DEVICE`, `PCM_INFO` | `0x81785501`, `0x80045530`, `0xC1205531` | 376, 4, 288 | which cards and devices there are |

A device of the kernel belongs to one program at a time. Therefore ALSA is only tried where there is no socket of PipeWire at all, and given back while nothing plays.

### 2.2 Faults of others, and what they mean here

| Fault | Where | Here |
| :--- | :--- | :--- |
| `CVE-2026-157456` | Linux, before 6.18.69 and 7.3.10: `STATUS` may give away 8 bytes of the kernel's stack as `audio_tstamp` | `audio_tstamp` is never read, and time stamps are not asked for. Only the kernel can close it |
| `CVE-2026-98314` | Linux: a race when a PCM timer is registered | Nothing but `controlC*` and `pcmC*D*` is opened |
| `CVE-2026-5674` | PipeWire up to 1.6.8: its layer for PulseAudio lets sandboxed programs out | The helper speaks PipeWire's own protocol, and the names it passes on have no control characters |
| `CVE-2026-37555` | libsndfile 1.2.2: 32-bit sizes of ADPCM blocks | Sizes have 64 bits and are compared with the file before memory is asked for |
| `CVE-2026-137081` | libFLAC 1.5.0: an encoder that is used again loses memory | The encoder's memory is a list that it keeps |
| `CVE-2026-137079` | libvorbis up to 1.3.7: a negative count for `memcpy` | No Vorbis, and every index is checked by the compiler or proven |
| Numbers near 0 that take 50 to 100 times as long | Processors, in floating point | There is no floating point |

### 2.3 What Nitpick gives, and what that means

- **No thread lives longer than the block that started it.** So the engine can't start its threads itself. The application does, with `drop audio_mixer(raw audio_shared(@e))` and two more, and `audio_stop` ends them.
- **Nothing borrowed crosses to another thread.** What the threads share is one block of words (`contracts/shared.npk`), whose address each of them gets; every word is read and written by atomic calls that check the place. Who writes a word is written next to its name, and nobody else does.
- **A trap ends the process.** Therefore nothing here can trap: sums that may get too large have 128 bits or wrap, and what stands in a file is compared before it is an index or a count.
- **Arrays of more than 1,024 elements** take the compiler minutes when they are in a struct. Tables and working memory are lists.

## 3. Technical Specification

### 3.1 Samples (`PORT-AUD-01`)

Samples are whole numbers of 32 bits with 30 fractional ones, so 1.0 is `1,073,741,824` and there is room for twice as much. Channels lie interleaved. Gains have 30 fractional bits too, and go up to 16. In the memory that threads share a sample of stereo is one word, left in its lower half. Times are microseconds.

Functions don't fail. What can go wrong with a file is an `AudioStatus`: `Ok`, `End`, `MoreBytes`, `NotThis`, `Damaged`, `Unsupported` or `TooLarge`.

### 3.2 What threads share (`PORT-AUD-02`)

- **`Shared`**: an address and a count of words. `get`, `set` and `add` are atomic, `peek` and `poke` for what a ring guards; outside of the block they give 0 or do nothing.
- **Rings** have one writer and one reader, sizes that are powers of two, and two counts that only grow. What the other side writes is believed only as far as it can be: counts that can't be are an empty ring without room.
- **Bells**: a word that is counted up, and whoever waits for it is woken (`futex`). Nobody waits without an end.
- **A page for the clock**: a count that is odd while the page is being written, and four numbers. A reader that meets a writer tries again.

The engine's block has 6.1 MiB: single words, commands for the mixer, voices that are over, texts for the helper, and for each stream 1 MiB of packets, 65,536 samples, the last 64 steps of the mixer and 1,024 marks that say which sample has which time.

### 3.3 The engine (`PORT-AUD-12`)

| Thread | What it does | When it waits |
| :--- | :--- | :--- |
| `audio_mixer` | takes commands, adds voices and streams, limits, and hands a quantum to the loudspeakers | for the helper's bell or the card, 100 ms at most |
| `audio_feeder` | decodes packets and converts them to the mix's rate and to stereo, a second ahead | for the application's bell, or 10 ms |
| `audio_control` | asks for real-time rights, starts the helper, watches it and starts another one, asks for the list of loudspeakers | for its bell, or 50 ms |

- **A voice** is a sound that was loaded: a gain, a place between the loudspeakers, a speed from 1/16 to 16 by a curve through four samples, and repetitions. The mixer says when one is over; only then may the application's side give its memory back.
- **A stream** gets packets with times. What comes before the time that was asked for, after a jump, is decoded and not heard. The first packet says when it begins, to the microsecond; later ones that are within 20 ms of where the samples are lead to no gap, for files round their times. Where sound is missing for up to a minute it is silent for as long; after a longer time, and when a packet comes from before, the clock moves. When packets don't come in time, the stream is silent until a whole quantum is there again.
- **Beginnings and ends** of what wasn't silent there take 240 samples, so that nothing clicks.
- **Files**: `audio_open` reads any of the three kinds, and `audio_go` finds any sample.
- **Without threads**: `audio_render` makes the same samples in a loop, as fast as it goes.

### 3.4 Ways to the loudspeakers (`PORT-AUD-03` to `PORT-AUD-05`)

- **The helper** (`driver/npkpw_drv.c`, 370 lines of C) answers three calls: open a stream, let it rest or go on, and list the loudspeakers. Samples go through a ring in memory that both have, without a call: PipeWire's own thread takes them, writes the clock's page and rings a bell. The helper can't start programs, write files away or open sockets other than local ones (`seccomp`), and gets only those variables of the environment that PipeWire's library knows.
- **What it says is not believed**: a page with numbers that can't be is passed over.
- **When it dies or hangs**, the mixer goes on by the processor's clock after 400 ms at most, and the control thread starts another one, at first after half a second and later after up to 30.
- **ALSA**: the best format that the device has (32, 24, 24 packed, 16 bits with noise that hides the rounding, or floating point), two channels or more, the mix's rate or the nearest above with a converter, and at least three quanta. An underrun costs a `PREPARE`, a suspended machine a `RESUME`, and a card that is gone sends the engine elsewhere.
- **`Auto`** is PipeWire when its socket is there, also while it fails for the moment; the first card that works, when there is none; and nobody otherwise.

### 3.5 Sleep

When nothing has played for five seconds (`rest_after_ms`), the mixer sleeps until something is asked for. The card is closed, or the helper's stream set inactive, after which PipeWire switches the card off by its own rules. All three threads wait for a bell, and look up every two seconds. Commands that start nothing, such as a gain, are done without waking anybody. `audible_us` stands still meanwhile. What is played next is heard from its first sample on, as soon as the card is there.

### 3.6 The clock

Who hands samples to the loudspeakers writes down at which moment how many of them had gone, and how many of those were still on their way. `audible_us` counts on from there, never beyond what was handed out and never backwards. `stream_state` looks up which samples of a stream that were, by the mixer's last 64 steps, and which time they have, by the marks of the feeder. It is right within 1.6 ms, and stands still while a stream is paused.

### 3.7 The mix (`PORT-AUD-06` to `PORT-AUD-08`)

- **The sum** has 64 bits, so no number of voices is too many.
- **The limiter** looks at peaks as ITU-R BS.1770 annex 2 measures them, on four times as many samples, 64 samples ahead, and keeps them at 1 dB below 1.0. It comes back by 63 % in a tenth of a second. Samples that are soft enough can't have such a peak, and aren't looked at.
- **Filters** are those of the Audio EQ Cookbook, with coefficients of 60 fractional bits and a past of 128: 146 decibels from the same in floating point.
- **Rates** are converted by a windowed sine (Kaiser, 100 dB) with up to 512 places between two samples, or the exact ones of 44.1 to 48 kHz and the like. Tables are computed when a converter is made.
- **Channels**: up to eight become two, with the gains of RFC 7845 section 5.1.1.5 for Opus, and the same for the order of WAV and FLAC.

### 3.8 WAV and FLAC (`PORT-AUD-09`, `PORT-AUD-10`)

- **WAV**: RIFF, RF64 and extensible files; whole numbers of 8 to 32 bits, floating point of 32 and 64 as integers of their bits, and IMA ADPCM. Written are RIFF and RF64.
- **FLAC** (RFC 9639): every kind of subframe, predictors up to 32, 4 to 32 bits with differences of 33, blocks up to 65,535. Both checksums of a frame are checked, and the MD5 sum of a file where somebody wants it. A place is found by the table of the file or by halving. The encoder has the fixed predictors and Rice codes, and makes files half the size of their samples.

### 3.9 Opus and Ogg (`PORT-AUD-11`)

- **The decoder** is the one of libopus 1.5.2 in its floating-point build, computed in whole numbers: the range decoder, speech (SILK) with its own resampler, music (CELT), both at once, changes between them, repetitions of lost speech, and everything that is made up for a lost packet. What the encoder's range coder ended with is checked for every packet.
- **How near**: the 12 vectors of RFC 8251 have all their final ranges; samples are at most 3.8e-7 from libopus; of 2,989 lost frames of speech all but 13 are the same.
- **Quirks are kept** where they are heard, for instance that comfort noise of 8 and 12 kHz forgets ten of its sixteen numbers, and not the last ones.
- **Several streams** in one packet (mapping families 0, 1 and 255) make up to 8 channels.
- **Ogg**: pages with their checksums, files behind files, streams among streams. What is missing in the middle takes as long as it would have taken. A jump begins 80 ms earlier, as RFC 7845 says.

### 3.10 Real-time rights

`real_time.npk` asks the kernel for `SCHED_FIFO` at 10, which works for users with `RLIMIT_RTPRIO`. Otherwise it asks `org.freedesktop.RealtimeKit1` on the system's bus for the rules, promises to keep the limit of time, and asks for the same or, when that is refused, for a better nice level. Where there is no RealtimeKit, as in a Flatpak, the desktop's portal gets the same calls. A refusal is no error.

### 3.11 What is different from the plan

| Planned | Built | Why |
| :--- | :--- | :--- |
| Typed errors `EAud*` from every function | `AudioStatus`, and functions that never fail | Nothing here can go wrong in a way that a program has to stop for; a player asks for the status when it cares |
| An optional summer in floating point (`WP-AUD-13`) | None; channels are brought down to two there | Whole numbers are fast enough: 64 voices take 2 % of a processor. Nothing can be denormal or no number at all |
| A port of libopus's fixed-point build | One of its floating-point build in whole numbers | The fixed-point one is farther from the vectors, and every distribution ships the other |
| Separate modules for the sink without a device, the router, the clock, events and the queue of what is over | Parts of `audio_engine.npk` and `engine_memory.npk` | Each is thirty lines that read the same words |
| `mmap` of ALSA's buffers, `SYNC_PTR` | `WRITEI_FRAMES` | One call of the kernel for each quantum, and no memory that a driver writes into while it is read |
| `inotify` on `/dev/snd` | Cards are looked for each second while there is none | It needs a descriptor and a thread's attention for something that happens once |
| A filter on the whole mix | None; `make_biquad` and `filtered` are there for who wants one | No consumer asked for it |
| The engine keeps playing silence | It sleeps | A card that plays silence keeps a notebook awake |
| `strace` and a count of blocks for the audit of the mixing thread | The calls that the compiled code can reach | It holds for every input, not only those of a test |
| Files named by standard: `wav_rf64`, `flac_rfc9639` | `wav`, `flac`, `opus...` | They are read more often than their RFCs |

## 4. Repository Layout & 13-Port Contract (`PORT-AUD-01..13`)

```
npkaudio/
├── LICENSE
├── README.md
├── nitpick.toml
├── docs/
│   └── OPUS-LICENSE.txt
├── driver/
│   └── npkpw_drv.c
├── research/
│   └── NPKAUDIO-MASTER-BLUEPRINT.md
├── roadmap/
│   ├── MILESTONES.md
│   └── PHASE0-CHECKLIST.md
├── scripts/
│   ├── build.sh
│   ├── build_driver.sh
│   ├── ci.sh
│   ├── nikos_gate.py
│   ├── verify_nikos.sh
│   └── verify_seed.sh
├── src/
│   ├── api/
│   │   └── npkaudio_api.npk
│   ├── backends/
│   │   ├── helper_interface.npk
│   │   ├── linux_alsa_pcm.npk
│   │   ├── pcm_io.npk
│   │   └── pipewire_shm_client.npk
│   ├── codecs/
│   │   ├── bits.npk
│   │   ├── flac.npk
│   │   ├── flac_encoder.npk
│   │   ├── md5.npk
│   │   ├── ogg.npk
│   │   ├── opus.npk
│   │   ├── opus_bands.npk
│   │   ├── opus_celt.npk
│   │   ├── opus_conceal.npk
│   │   ├── opus_file.npk
│   │   ├── opus_range.npk
│   │   ├── opus_silk.npk
│   │   ├── opus_streams.npk
│   │   ├── opus_tables.npk
│   │   └── wav.npk
│   ├── contracts/
│   │   ├── audio_types.npk
│   │   └── shared.npk
│   ├── dsp/
│   │   ├── channels.npk
│   │   ├── filters.npk
│   │   ├── fixed_math.npk
│   │   ├── limiter.npk
│   │   └── resampler.npk
│   ├── engine/
│   │   ├── audio_engine.npk
│   │   ├── audio_file.npk
│   │   ├── earcons.npk
│   │   ├── engine_memory.npk
│   │   ├── feeder.npk
│   │   ├── mixer.npk
│   │   ├── real_time.npk
│   │   └── to_mix.npk
│   └── seed/
│       └── npkaudio_seed.npk
└── tools/
    └── files.npk
```

Everything that others use is in `src/api/npkaudio_api.npk`. The names of the plan are in brackets where they were others.

| Port | Modules | What it offers | Who uses it |
| :--- | :--- | :--- | :--- |
| **`PORT-AUD-01`** | `src/contracts/audio_types.npk` | `AudioCodec` (`AudioCodecKind`), `AudioTrackInfo`, `PrivateForm`, `AudioStatus`, `AudioBackend` (`AudioBackendKind`), `RealTimeGrant`, `ONE_Q30` | all modules; `npkvideo` for the tracks of files; `npkgui` |
| **`PORT-AUD-02`** | `src/contracts/shared.npk`, `src/engine/engine_memory.npk` | `Shared`, `Ring` (`SpscPcmRing`, `SpscCmdRing`), `ring_state` (`spsc_query_counts`), `ring_put`, `ring_take`, `ClockPage` (`AudioClockPage`), `tell_clock`, `read_clock` | the ports below |
| **`PORT-AUD-03`** | `src/backends/pipewire_shm_client.npk` | `start_helper`, `helper_active`, `helper_sinks`, `end_helper`, `helper_ring`, `helper_state` (`PipeWireShmBackend`) | `PORT-AUD-12` |
| **`PORT-AUD-04`** | `src/backends/linux_alsa_pcm.npk`, `src/backends/pcm_io.npk` | `AlsaOut` (`AlsaPcmBackend`), `alsa_out`, `alsa_fill`, `alsa_push`, `alsa_waiting`, `alsa_close`, `sound_devices`, `PcmIo` for cards made of code | `PORT-AUD-12` |
| **`PORT-AUD-05`** | `src/engine/audio_engine.npk` | `offline_mixer`, `audio_render` (`OfflineAudioSink`); the choice of a way is inside (`AudioBackendRouter`) | tests; whoever writes a mix into a file |
| **`PORT-AUD-06`** | `src/dsp/filters.npk`, `src/dsp/fixed_math.npk` | `GainRamp`, `pan_gains`, `make_biquad`, `filtered`, `gain_of_db` | `PORT-AUD-12`, applications |
| **`PORT-AUD-07`** | `src/dsp/limiter.npk`, `src/dsp/channels.npk` | `Limiter` (`TruePeakLimiter64`), `new_limiter`, `limited`, `two_of`, `to_two` | `PORT-AUD-12` |
| **`PORT-AUD-08`** | `src/dsp/resampler.npk` | `Resampler` (`PolyphaseSrc147x160`, `PolyphaseSrcAny`), `new_resampler`, `resample`, `finish_resampling` | `PORT-AUD-12`, applications |
| **`PORT-AUD-09`** | `src/codecs/wav.npk` | `wav_open`, `wav_decode`, `wav_begin`, `wav_encode` | `PORT-AUD-12`, applications |
| **`PORT-AUD-10`** | `src/codecs/flac.npk`, `src/codecs/flac_encoder.npk` | `flac_open` (`flac_parse_codec_private`), `flac_decode_frame`, `flac_find`, `FlacDecoder`, `FlacEncoder`, `flac_begin`, `flac_add`, `flac_finish` | `PORT-AUD-12`, applications |
| **`PORT-AUD-11`** | `src/codecs/opus.npk`, `src/codecs/opus_streams.npk`, `src/codecs/opus_file.npk`, `src/codecs/ogg.npk` | `opus_head` (`opus_parse_head`, `opus_parse_dops`), `opus_streams_decode` (`opus_decode_packet`), `opus_streams_lost` (`opus_decode_lost`), `OpusDecoder`, `opus_open`, `opus_read`, `opus_go`, `ogg_page` | `PORT-AUD-12` |
| **`PORT-AUD-12`** | `src/engine/audio_engine.npk`, `src/engine/audio_file.npk`, `src/engine/earcons.npk` | `EngineConfig`, `AudioEngine`, `EngineStatus`, `StreamState` (`StreamClock`), `audio_engine` (`audio_engine_create`), `audio_mixer` (`audio_rt_thread`), `audio_feeder` (`audio_feeder_thread`), `audio_control` (`audio_control_task`), `audio_play`, `stream_open` (`audio_stream_open`), `stream_push` (`audio_stream_push_packet`), `stream_flush`, `stream_state` (`audio_stream_clock`), `audible_us` (`audible_pts_us`), `audio_open`, `earcon` | the bridge of `npkgui` between sound and video (`PORT-F3I-02`, `PORT-F3I-04`), `npkforge` |
| **`PORT-AUD-13`** | none yet | AAC-LC, deferred with `WP-AUD-31` | `PORT-AUD-12` |

### 4.1 The page that the helper and the engine share

In words of 8 bytes, 64 KiB behind the beginning of the bridge's region. The helper refuses a page whose first word is another.

| Word | Written by | What |
| :--- | :--- | :--- |
| 0 | engine | `0x4E504B4155443032`, "NPKAUD02" |
| 1, 2 | engine | how many samples the ring has, a power of two, and the rate |
| 8, 16 | engine; helper | how many samples were ever put in, and taken |
| 24 | helper | the bell: one more, and a `FUTEX_WAKE`, each time that samples are taken or the state changes |
| 32 | helper | 1 connecting, 2 playing, 3 paused, 4 failed |
| 40 to 45 | helper | the clock: an even number when it is whole, the moment (`CLOCK_MONOTONIC`), samples taken until then, samples of these that weren't heard yet, the rate, and how many are taken at once |
| 48 | helper | how often there weren't enough |
| 512 ... | engine | the ring: a sample of stereo in each word, with 30 fractional bits |

## 5. Work Packages (`WP-AUD-01..31`)

Every file belongs to one of them; `tests/check_npkaudio_plan.py` compares this table with the repository.

| WP | Title | Files | Gates |
| :--- | :--- | :--- | :--- |
| **`WP-AUD-01`** | Types | `nitpick.toml`, `scripts/build.sh`, `scripts/verify_seed.sh`, `src/contracts/audio_types.npk`, `src/seed/npkaudio_seed.npk` | `AT-AUD-01` |
| **`WP-AUD-02`** | Memory between threads, and rings | `src/contracts/shared.npk`, `tests/wp01_shared.{npk,py}` | `AT-AUD-02`, `AT-AUD-06` |
| **`WP-AUD-03`** | What is over goes back | `src/engine/engine_memory.npk` | `AT-AUD-06` |
| **`WP-AUD-04`** | The clock | (in `src/engine/engine_memory.npk` and `src/engine/audio_engine.npk`) | `AT-AUD-03` |
| **`WP-AUD-05`** | The helper for PipeWire | `driver/npkpw_drv.c`, `scripts/build_driver.sh`, `src/backends/helper_interface.npk` | `AT-AUD-04` |
| **`WP-AUD-06`** | Its client | `src/backends/pipewire_shm_client.npk`, `tests/daemon.py` | `AT-AUD-04` |
| **`WP-AUD-07`** | ALSA's cards and what they can | `src/backends/pcm_io.npk` | `AT-AUD-05` |
| **`WP-AUD-08`** | Playing on them | `src/backends/linux_alsa_pcm.npk`, `tests/wp08_alsa.{npk,py}` | `AT-AUD-05`, `AT-AUD-07` |
| **`WP-AUD-09`** | Underruns, sleep and unplugging | `tests/vm_cards.{npk,py}` | `AT-AUD-05` |
| **`WP-AUD-10`** | Nobody, and the choice of a way | (in `src/engine/audio_engine.npk`) | `AT-AUD-08` |
| **`WP-AUD-11`** | Mathematics and gains | `src/dsp/fixed_math.npk`, `tests/wp11_dsp.{npk,py}` | `AT-AUD-09` |
| **`WP-AUD-12`** | Filters | `src/dsp/filters.npk` | `AT-AUD-09` |
| **`WP-AUD-13`** | Channels | `src/dsp/channels.npk` | `AT-AUD-10` |
| **`WP-AUD-14`** | Rates | `src/dsp/resampler.npk` | `AT-AUD-11` |
| **`WP-AUD-15`** | The limiter | `src/dsp/limiter.npk` | `AT-AUD-10` |
| **`WP-AUD-16`** | WAV | `src/codecs/wav.npk`, `tests/wp16_wav.{npk,py}`, `tests/sndfile.py` | `AT-AUD-12` |
| **`WP-AUD-17`** | FLAC: bits, headers and checksums | `src/codecs/bits.npk`, `tests/assets.{lock,py}` | `AT-AUD-13` |
| **`WP-AUD-18`** | FLAC: samples | `src/codecs/flac.npk`, `tests/libflac.py` | `AT-AUD-14` |
| **`WP-AUD-19`** | FLAC: MD5, places and the encoder | `src/codecs/{md5,flac_encoder}.npk`, `tests/wp17_flac.{npk,py}` | `AT-AUD-14`, `AT-AUD-15` |
| **`WP-AUD-20`** | Ogg, and files with Opus | `src/codecs/{ogg,opus_file}.npk`, `tests/wp20_ogg.{npk,py}`, `tests/oggwriter.py` | `AT-AUD-16` |
| **`WP-AUD-21`** | Opus: packets, the range decoder and music | `src/codecs/{opus_range,opus_tables,opus_bands,opus_celt}.npk` | `AT-AUD-17` |
| **`WP-AUD-22`** | Damaged files | (in the suites of the codecs) | `AT-AUD-18` |
| **`WP-AUD-23`** | The engine | `src/engine/{audio_engine,audio_file,mixer,feeder,to_mix}.npk`, `src/api/npkaudio_api.npk`, `tests/wp23_mixer.{npk,py}` | `AT-AUD-06`, `AT-AUD-19` |
| **`WP-AUD-24`** | Real-time rights, sleep, and other loudspeakers | `src/engine/real_time.npk`, `tests/wp24_live.{npk,py}`, `tests/wp24_rest.npk` | `AT-AUD-20` |
| **`WP-AUD-25`** | Sounds of its own | `src/engine/earcons.npk` | `AT-AUD-20` |
| **`WP-AUD-26`** | Proofs, and the audit of the mixing thread | `scripts/verify_nikos.sh`, `scripts/nikos_gate.py`, `tests/nikos_gate.py`, `tests/nikos_unproven.json`, `tests/npkc_prepared.py`, `tests/veil.npk`, `tests/wp26_proofs.{npk,py}` | `AT-AUD-06`, `AT-AUD-21` |
| **`WP-AUD-27`** | The same at `-O0` and `-O2`, and what it costs | `tests/wp27_bench.{npk,py}` | `AT-AUD-09`, `AT-AUD-22` |
| **`WP-AUD-28`** | Documents and the machines that test | `README.md`, `roadmap/MILESTONES.md`, `scripts/ci.sh`, `tools/files.npk`, `tests/{suite.py,batch.npk,words.npk,wp28_readme.py,check_npkaudio_plan.py}`, `.github/workflows/ci.yml`, `.github/ci/{pins.env,requirements.txt,setup-tools.sh}` | `AT-AUD-22` |
| **`WP-AUD-29`** | Opus: speech | `src/codecs/opus_silk.npk` | `AT-AUD-17` |
| **`WP-AUD-30`** | Opus: both, changes, losses and many channels | `src/codecs/{opus,opus_conceal,opus_streams}.npk`, `docs/OPUS-LICENSE.txt`, `tests/wp19_opus.{npk,py}`, `tests/{libopus,signals}.py` | `AT-AUD-16`, `AT-AUD-17` |
| **`WP-AUD-31`** | AAC-LC (deferred) | (none yet) | `AT-AUD-23` |

## 6. Acceptance Gates (`AT-AUD-01..23`)

What was measured is in [MILESTONES.md](../roadmap/MILESTONES.md).

1. **`AT-AUD-01`** Everything compiles with `--extra-picky=no-wildx`; no C library is linked; raw pointers are only in `contracts/shared.npk`.
2. **`AT-AUD-02`** A million words go through a ring between two threads, ten times at `-O0` and `-O2`: none is lost, none is torn and none comes twice. Counts that can't be give neither samples nor room.
3. **`AT-AUD-03`** The clock of a stream is right within 1.6 ms, also after jumps, pauses and gaps. It never goes back, not when the helper or PipeWire dies, either. A page that is read while it is written is whole.
4. **`AT-AUD-04`** With a PipeWire of its own: no gap with quanta of 256, 1,024 and 4,096 samples, and what is recorded there is what was played.
5. **`AT-AUD-05`** 55 cards made of code with all kinds of limits get the best format that they have; after an underrun and a suspend the next sample follows. In a virtual machine with Linux what goes into `snd-aloop` comes out of it, sample by sample, and a card that runs dry goes on.
6. **`AT-AUD-06`** In the compiled program nothing that `mix` can reach asks for memory, calls the kernel, or waits, and the step around it reaches only the clock, one wait and the card.
7. **`AT-AUD-07`** `audio_tstamp` is never read, and what the kernel leaves as it was is taken for nothing.
8. **`AT-AUD-08`** After a `SIGKILL` of the helper, twice, and an end of PipeWire, the sound comes back by itself, and the clock goes on all the time. Without PipeWire and card time passes, too.
9. **`AT-AUD-09`** Filters are at least 140 decibels from the same in floating point. Near silence they take no longer. Everything is the same at `-O0` and `-O2`.
10. **`AT-AUD-10`** With sounds of any loudness the peaks of the mix stay below 1.0 of the device between samples, too, and sounds below the ceiling pass as they are.
11. **`AT-AUD-11`** Between 14 pairs of rates from 8 to 192 kHz everything but the sine that went in is 95 decibels or more below it.
12. **`AT-AUD-12`** Every kind of WAV that libsndfile writes is read as it reads it, and the other way round. Sizes that are larger than the file are cut, before memory is asked for.
13. **`AT-AUD-13`** No frame of FLAC with a wrong checksum is taken.
14. **`AT-AUD-14`** All test files of the IETF's CELLAR group have their MD5 sums.
15. **`AT-AUD-15`** What the encoder writes is read by libFLAC as what it was.
16. **`AT-AUD-16`** 300 files of Ogg, and 60 of libsndfile, have exactly the samples that they say, from their first to their last; a jump to any of them gives the same as reading up to there, once the decoder has had 80 ms.
17. **`AT-AUD-17`** All 12 vectors of RFC 8251 with every final range; 400 random streams as libopus decodes them.
18. **`AT-AUD-18`** 130,000 damaged files and packets of all kinds end, without a trap. Damaged packets of Opus are read as libopus reads them.
19. **`AT-AUD-19`** 300 random sessions with up to 64 voices are bit for bit what a model makes; in 160 streams each sample comes when its time has come.
20. **`AT-AUD-20`** RealtimeKit and the portal, made of code, are asked within their rules, and a refusal changes nothing else. Another loudspeaker takes over while something plays. While nothing plays nobody wakes up. The seven sounds are what they were.
21. **`AT-AUD-21`** NIKOS finds the harnesses `SAFE`, and nothing works with floating point.
22. **`AT-AUD-22`** All of it runs on machines without a sound device, and what sound costs stays below the limits of `tests/wp27_bench.py`.
23. **`AT-AUD-23`** (deferred with `WP-AUD-31`) The conformance streams of AAC-LC.

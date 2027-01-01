# npkaudio

[![CI](https://github.com/shaglama/npkaudio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/shaglama/npkaudio/actions/workflows/ci.yml)

Sound for Linux programs in [Nitpick](https://github.com/alternative-intelligence-cp/nitpick): it plays, mixes, decodes WAV, FLAC and Opus, and says which sample is heard right now. Without a C library in the process, and without
floating point. Part of the [npkgui](https://github.com/shaglama/npkgui) stack, where [npkvideo](https://github.com/shaglama/npkvideo) keeps its pictures in step with this clock.

- **PipeWire can crash, and the program goes on.** Its library runs in a small helper of its own. When that dies, or PipeWire itself, time passes in silence, and as soon as there is another one the sound is back where it
  should be. Without PipeWire it plays on the card itself, by ALSA's calls to the kernel.
- **The thread that mixes is never late because of this library.** It asks for no memory, takes no lock and calls the kernel only to wait: the tests read that off the compiled code.
- **A clock for lips.** For each stream it says which moment is at the loudspeaker, within 1.6 ms, and never goes back, whatever happens to the device.
- **Opus to the last bit.** Every one of the 12 conformance vectors, and 100,000 damaged packets, are read exactly as libopus 1.5.2 reads them, and lost speech sounds the same.
- **Nothing that a file says can hurt.** Lengths are checked before memory is asked for, and a damaged file is silent where it is damaged, or refused.
- **It sleeps.** When nothing has played for five seconds, no thread wakes up any more and the card may switch itself off. What is played next is heard from its first sample on.
- **The same sound everywhere**, to the last bit, for the mix is computed in whole numbers.

## Use

Check out this repository next to [npkbus](https://github.com/shaglama/npkbus) and [Nitpick](https://github.com/alternative-intelligence-cp/nitpick), and import its one public file by a relative path. This plays a file, and a
short sound after it:

```nitpick
use "../../npkaudio/src/api/npkaudio_api.npk".*;

async func:listen = bool(fixed uint8[]:file, string:helper) {
    EngineConfig:c = raw engine_config(helper, "My player");                // the program that scripts/build_driver.sh makes, and what a desktop's mixer shows
    AudioEngine:e = raw audio_engine(@c);
    bool:good = false;
    {
        drop audio_mixer(raw audio_shared(@e));                             // three threads, which end with this block
        drop audio_feeder(raw audio_shared(@e));
        drop audio_control(raw audio_shared(@e));

        int64:music = raw audio_load_file(@e, file, 600i64);                // WAV, FLAC or Ogg with Opus, here up to ten minutes of it
        good = (raw audio_play(@e, music, ONE_Q30 / 2i64, 0i64)) != 0i64;   // half as loud, and in the middle
        while ((raw audio_voices(@e)) > 0i64) unbounded { relay (await sleep(raw duration_ms(10i64))); }

        List<int32>:chime = raw earcon(Earcon.Done, c.rate);
        discard(raw audio_play(@e, raw audio_load(@e, chime[0i64...chime.count]), ONE_Q30, 0i64));
        while ((raw audio_voices(@e)) > 0i64) unbounded { relay (await sleep(raw duration_ms(10i64))); }
        drop audio_stop(@e);
    }
    drop audio_close(@e);
    pass good;
};
```

None of the calls waits, and none fails: what can't be played is silent, and says so. Samples and gains are whole numbers with 30 fractional bits, so that `ONE_Q30` is 1.0.

| | |
| :--- | :--- |
| The engine | `engine_config`, `audio_engine`, `audio_works`, `audio_shared`, `audio_stop`, `audio_close`; its threads `audio_mixer`, `audio_feeder`, `audio_control`; `audio_status`, `audible_us` |
| Short sounds | `audio_load`, `audio_load_file`, `audio_unload`, `audio_play`, `audio_play_as` with a speed and repetitions, `audio_stop_voice`, `audio_stop_all`, `audio_voice_gain`, `audio_voice_place`, `audio_voices` |
| Everything | `audio_master_gain`, `audio_mute` |
| Streams | `stream_open` with what a demuxer knows, `stream_push` a packet of Opus, FLAC or PCM with its time, `stream_end`, `stream_flush` after a jump, `stream_pause`, `stream_gain`, `stream_close`; `stream_state` has the clock |
| Loudspeakers | `audio_ask_outputs`, `audio_has_outputs`, `audio_outputs`, `audio_choose_output`; `sound_devices` for ALSA's |
| Files | `audio_open`, `audio_read`, `audio_go` to any sample, `audio_read_all`, `audio_comment` |
| Writing | `wav_begin`, `wav_encode`; `flac_begin`, `flac_add`, `flac_finish` |
| Without threads | `offline_mixer`, `audio_render`: the same mix as samples, for tests and files |
| Sounds of its own | `earcon`: done, failed, warning, message, chosen, toggled, error |
| Parts | `new_resampler`, `resample`, `finish_resampling`; `make_biquad`, `filtered`; `gain_of_db` |

What to know before relying on it:

- **`AudioBackend.Auto`** is PipeWire when its socket is there, otherwise the first card of ALSA that works, and otherwise nobody, in which case time passes all the same. While PipeWire runs, its cards are never taken away
  from it. `audio_status` says what it is.
- **64 sounds and 4 streams** play at once. Sounds are decoded in full when they are loaded; streams keep up to 1.4 s of samples and 1 MiB of packets, and `stream_push` says `Full` when there is no more room.
- **Everything is mixed in stereo at one rate**, 48 kHz unless `rate` says otherwise. Up to 8 channels are brought down to two, with the gains of RFC 7845 for Opus.
- **A limiter** keeps the peaks between samples 1 dB below the top, 1.4 ms ahead.
- **A sample is heard** 17 ms after it was mixed when PipeWire asks for 256 at a time, and 49 ms with 1,024, which is usual.
- **Real-time rights** are taken where the user has them, and asked of RealtimeKit otherwise. Both may be refused: then a machine that is very busy can make gaps, which `gaps` counts.
- **Recording isn't here**, and neither are MP3, Vorbis and AAC. Nor are effects, but for filters.
- **Opus** is decoded about 70 times as fast as it sounds, a third of the speed of libopus.

## How it is tested

No sound device of the machine is ever used: the tests have a PipeWire of their own, an ALSA card made of code, and Linux with its cards without hardware in a virtual machine.

| | |
| :--- | :--- |
| Opus | The 12 vectors of RFC 8251, 400 random streams with 38,659 packets and 2,989 lost ones next to libopus, and 100,000 damaged packets |
| Ogg | 300 files, 60 of them of libsndfile, 2,040 jumps to any sample, 64 in surround, chained and multiplexed ones; 109 with pages missing or damaged, 4,000 spoiled ones |
| FLAC | All 74 test files of the IETF with their MD5 sums, 352 jumps, 576 files written here and read by libFLAC, 6,000 damaged ones |
| WAV | Every kind of sample in RIFF, RF64 and extensible files both ways with libsndfile, 20,000 spoiled ones |
| The mixer | 300 random sessions bit for bit what a model in Python makes; 160 streams in which each sample comes at its time |
| Filters and rates | 146 decibels from the same in floating point; between 14 pairs of rates 99 decibels above what is wrong |
| PipeWire | Quanta of 256 to 4,096 without a gap; the helper killed, the daemon ended and started again, another loudspeaker chosen, sleeping and waking |
| ALSA | 55 cards made of code with all kinds of limits, and trouble; on Linux's `snd-aloop` what comes out is what went in, sample by sample |
| Proofs | NIKOS: the functions that read bytes of files, and the mathematics, do no undefined operation and read nothing outside, whatever they get |

```sh
python3 tests/assets.py                 # recordings and vectors, and the source of libopus, into ~/.cache/npkaudio
python3 tests/suite.py --references     # numpy
scripts/ci.sh                           # every gate
```

It needs Linux on x86-64, LLVM 20.1.8, a C compiler, `libpipewire-0.3-dev`, `pipewire-bin`, `libflac14`, `libsndfile1`, Python 3.14, and the repositories above. The proofs need NIKOS; without it `NPKAUDIO_ALLOW_NO_NIKOS=1`
leaves them out. The virtual machine needs QEMU, and is left out without it.

| | |
| :--- | :--- |
| `src/api` | The file to import |
| `src/engine` | The engine and its threads, the mixer, streams, files, earcons, real-time rights |
| `src/codecs` | WAV, FLAC with an encoder, Opus, and Ogg: they take bytes and give samples, and know nothing of files or threads |
| `src/dsp` | Filters, gains, the limiter, rates, channels, and the mathematics in whole numbers |
| `src/backends` | PipeWire through the helper, and ALSA |
| `driver` | The helper, the only C here; it runs in a process of its own |
| `src/contracts` | What all of them share: types, memory between threads, rings |
| [Blueprint](research/NPKAUDIO-MASTER-BLUEPRINT.md) | The design, the interfaces that others rely on, the work packages and their acceptance tests |
| [Milestones](roadmap/MILESTONES.md) | Where it stands, and what was measured |

## License

Apache-2.0. See [LICENSE](LICENSE). The Opus decoder follows the one of RFC 6716 and libopus, and has its tables: [their license](docs/OPUS-LICENSE.txt), BSD with three clauses, applies to `src/codecs/opus*.npk`.

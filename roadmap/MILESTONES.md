# What was measured

The numbers behind the gates of the [blueprint](../research/NPKAUDIO-MASTER-BLUEPRINT.md), section 6, on 2026-12-31, with PipeWire 1.6.2, libopus 1.5.2, libsndfile 1.2.2 and libFLAC 1.5 on Linux 7.0. Each is asserted by the test that is named;
`tests/check_npkaudio_plan.py` compares the list of gates with the blueprint. No loudspeaker of a real machine has been measured: what comes out of PipeWire and out of Linux's cards without hardware is compared with what went in.

| Gate | Result | Test |
| :--- | :--- | :--- |
| `AT-AUD-01`, `AT-AUD-21` | Every file compiles with `--extra-picky=no-wildx`. NIKOS: seven harnesses for the functions that read bytes of files, and the seed, `SAFE`. 1,032 functions of a whole program without floating point | all, `wp26_proofs.py`, `check_npkaudio_plan.py` |
| `AT-AUD-02`, `AT-AUD-06` | Ten times a million words between two threads, at 14 million words in a second. `mix` reaches nothing of the runtime but its traps; the thread around it the clock, one wait and the card | `wp01_shared.py`, `wp26_proofs.py` |
| `AT-AUD-03`, `AT-AUD-19` | 300 random sessions bit for bit what a model in Python makes; 160 streams of PCM, FLAC and Opus whose clock is right within 1.6 ms; 64 voices at once | `wp23_mixer.py` |
| `AT-AUD-04`, `AT-AUD-08` | Quanta of 256, 1,024 and 4,096 samples without a gap; a sample is heard after 17, 49 and 177 ms. Two helpers killed, and PipeWire ended and started again: it plays on, and the clock has gone on | `wp24_live.py` |
| `AT-AUD-05`, `AT-AUD-07` | 55 cards made of code. On Linux in a virtual machine 96,000 samples come through `snd-aloop` as they were; `snd-dummy` runs dry once and goes on; the engine is heard after 23 ms | `wp08_alsa.py`, `vm_cards.py` |
| `AT-AUD-09`, `AT-AUD-10`, `AT-AUD-11` | Filters 146 decibels from floating point; 14 pairs of rates 99 decibels above everything that is wrong; the limiter lets 0.28 decibels beyond its ceiling of -1, between samples | `wp11_dsp.py`, `wp23_mixer.py` |
| `AT-AUD-12`, `AT-AUD-18` | 74 files of libsndfile, and 20 that it reads; 60,036 numbers in floating point to the nearest. Of 20,000 spoiled files 6,770 are still files | `wp16_wav.py` |
| `AT-AUD-13`, `AT-AUD-14`, `AT-AUD-15` | 74 files of the IETF have their sums; 352 places; 576 files written here, at 48 % of the size of their samples, read by libFLAC; 6,000 damaged ones | `wp17_flac.py` |
| `AT-AUD-16` | 300 files with 2,040 jumps, 60 of libsndfile, 64 in surround, chained and multiplexed ones; 109 with pages missing are as long as before; 4,000 damaged ones | `wp20_ogg.py` |
| `AT-AUD-17` | The 12 vectors of RFC 8251 with every final range, at most 3.8e-7 from libopus and at least 66 decibels from the RFC's own samples. 400 streams with 38,659 packets; of 2,989 lost frames of speech all but 13 the same; 100,000 damaged packets read as libopus reads them | `wp19_opus.py` |
| `AT-AUD-20` | RealtimeKit and the portal are asked for no more than they say. Asleep the mixer wakes once in two seconds. The sums of the seven earcons | `wp24_live.py`, `wp27_bench.py` |
| `AT-AUD-22` | For a second of sound in stereo: 1.7 ms for WAV, 4 for FLAC, 11 to 15 for Opus; 1.4 for an empty mix and 19 for 64 voices (Xeon Gold 6146) | `wp27_bench.py`, CI |
| `AT-AUD-23` | Deferred with AAC-LC | |

## Found on the way

- libopus 1.5.2 forgets, when comfort noise of 8 or 12 kHz begins anew, ten of the filter's sixteen numbers and not its last ones. That is heard, and so it's the same here.
- What Ubuntu ships as libopus is built with a network that makes up lost packets, and then leaves out a correction at 16 kHz. The tests build libopus from its source.
- libsndfile 1.2.2 doesn't leave out the samples at the beginning of an Ogg file that was cut from a longer one.
- A mixer that plays silence costs little, but keeps the card and the processor awake. So this one sleeps.

## Milestones

Everything but AAC-LC (`WP-AUD-31`) is there.

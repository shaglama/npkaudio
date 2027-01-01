#!/usr/bin/env python3
"""WP-AUD-26 (AT-AUD-06, 21): what can be known without running anything.

- NIKOS proves the functions that read bytes of strangers, and the mathematics behind them.
- Nothing works with floating point.
- Mixing reaches no call of the kernel, no memory that is asked for, no lock and no other thread: in the program as it is compiled, whatever it is called with. Around it there are only the clock, the one wait and the card."""

from pathlib import Path
import re

import suite

program = suite.Program(Path(__file__).with_suffix(".npk"))
program.both()
program.prove("proof_packet", "proof_head", "proof_page", "proof_range", "proof_sizes", "proof_sums", "proof_clock", domains="interval")

engine = suite.Program(Path(__file__).with_name("wp24_live.npk"))
engine.no_floats()
calls = {m[1]: set(re.findall(r'call [^@\n]*@"?([\w.$<>,: -]+?)"?\(', m[2])) for m in re.finditer(r'^define [^@]*@"?([\w.$<>,: -]+?)"?\((.*?)^}', engine.ir.read_text(), re.S | re.M)}


def reached(root: str, *without: str) -> set[str]:
    """What a function may call, and what these may, as far as the runtime"""
    seen, left = set(), [root]
    while left:
        name = left.pop()
        if name not in seen and name not in without:
            seen.add(name)
            left += calls.get(name, ())
    return {name for name in seen if name not in calls and not name.startswith("llvm.")}


assert reached("npk.mixer.mix") == {"npk_chain_reset", "npk_trap"}, reached("npk.mixer.mix")
# Lists of samples have room for the largest quantum from the beginning: tests/wp08_alsa.npk looks
around = reached("npk.audio_engine.one_step", "npk.audio_engine.open_card", "npk.prelude.list_reserve<int32>")
assert around <= {"npk_chain_reset", "npk_trap", "npk_raise", "npk_sys6", "npk_mono_now"}, around
print(f"WP-26 PASS: {len(calls):,} functions without floating point; mixing calls nothing but itself, and the thread around it only the kernel's clock, its waiting and the card")

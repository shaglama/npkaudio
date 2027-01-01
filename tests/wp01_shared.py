#!/usr/bin/env python3
"""WP-AUD-01, 02, 04 (AT-AUD-01, 02, 03, 06): what threads share. A million words go through a ring without a lock, none is lost and none comes twice; a page of several numbers is read as a whole or not at all, while the other
thread writes it; whoever waits is woken, or goes on when the time is over. What the other side writes may be nonsense, and nothing outside of the block is ever touched."""

from pathlib import Path

import suite

program = suite.Program(Path(__file__).with_suffix(".npk"))
for _ in range(suite.count(10)):
    assert program.both() == b"0 1"
print("WP-01 PASS: ten times a million words between two threads at -O0 and -O2")

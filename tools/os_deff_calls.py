#!/usr/bin/env python3
"""The OS calls each deff makes over its whole run in the ROM with its scheduler (a replay of the ROM's own code, not a capture).

Same harness as os_deff_runs.py (os_unicorn boot, deff_start injected in attract, zero arguments, task end watched), but logs, for the whole
life of the deff task and its children, every snd_play, leff_start / leff_stop, tube_show_start / tube_show_stop and deff_start call with its
tick relative to the deff's start. OS ticks are 16.000 ms (IO ISR 0x12070).

Usage: TRON_ROM=trn_174h.bin os_deff_calls.py OUT.csv [first last] [--max TICKS]
Output columns: deff, tick, call, r0 (sound call / lamp effect / tube show / deff id), caller
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os_unicorn as O
import os_deff_runs as R

CALLS = {0x2c8f4: "snd_play", 0x87ac: "leff_start", 0xc404: "leff_stop", 0x0101b824: "tube_show_start", 0x0101baac: "tube_show_stop",
         0x280b0: "deff_start", R.TASK_CREATE: "task_create", R.HOLD_FRAMES: "hold"}


def machine():
    m = O.boot()
    m.rtc()
    m.stub(0x6180, lambda mm: 0)
    m.hooks.append(lambda mm: mm.write32(0x37264, max(0, mm.read32(0x37264) - 1)))
    log = m.trace(CALLS)
    for n in (18, 19, 20, 21):
        m.set_switch(n, True)
    m.tick(900)
    return m, log


if __name__ == "__main__":
    args = sys.argv[1:]
    mx = 800
    if "--max" in args:
        i = args.index("--max")
        mx = int(args[i + 1])
        del args[i:i + 2]
    first, last = (int(args[1]), int(args[2])) if len(args) >= 3 else (1, 145)
    with open(args[0], "w") as f:
        f.write("deff,tick,call,r0,caller\n")
        for d in range(first, last + 1):
            m, log = machine()
            n0 = len(log)
            r = R.run_deff(m, log, d, mx)
            if not r:
                continue
            t0 = None
            for e in log[n0:]:
                if e[1] == "deff_start" and e[2] == d and t0 is None:
                    t0 = e[0]
                if t0 is None or e[1] in ("task_create", "hold"):
                    continue
                f.write("%d,%d,%s,0x%x,0x%x\n" % (d, e[0] - t0, e[1], e[2], e[6]))
            f.flush()

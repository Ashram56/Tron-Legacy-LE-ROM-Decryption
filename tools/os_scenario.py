#!/usr/bin/env python3
"""Replay a reference scenario script (rom_data/states/traces/<name>.txt) on the ROM booted by os_unicorn.py.

The scenario commands are the ones the reference tracer ran (start N, wait S, mark TEXT, poke ADDR VALUE, hit SW,
release SW); the ROM runs unmodified with its own scheduler, so every call it makes is visible, including the ones the
reference trace does not log (rules_refresh_request, FUN_0100f164, ...). The output is one JSON line per call:
{"t": seconds, "ev": name, "r0": .., "caller": ..}.

Hardware the harness plays: trough switches 18-21 closed (switch 21 opens when the trough up-kicker, coil 1, fires and closes at `drain`), the coin and start switches, the switch scan (os_unicorn),
the real-time clock read (answered), the start-up lock-out counter RAM 0x37264 (counted down once per tick; 0x6180
would show "this machine will not operate" because the clock chip is absent).

Usage: TRON_ROM=trn_174h.bin os_scenario.py SCENARIO.txt OUT.jsonl [--stop SECONDS] [--watch ADDR,ADDR]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os_unicorn as O

TICK = 0.01626
LAST = None
CALLS = {
    0x280b0: "deff_start", 0x87ac: "leff_start", 0xc404: "leff_stop", 0x2c8f4: "snd_play", 0x178c: "audit_add",
    0x0101b824: "tube_show_start", 0x0101baac: "tube_show_stop", 0x19648: "rules_refresh_request",
    0x0100f164: "FUN_0100f164", 0x2340c: "score_add", 0xb624: "task_create", 0x6970: "coil_pulse",
    0x65d8: "game_flag_set", 0x6588: "game_flag_clear", 0x20afc: "game_start",
    0xfc20: "coin_door_key",          # FUN_0000fc20(switch, mask): BACK 1, MINUS 2, PLUS 4, SELECT 8
    0x2c950: "snd_play2",             # r0 = sound id (the high-score entry speech 0x39 uses it)
    0x4cf0: "credit_add",             # FUN_00004cf0(kind, n): the credit / token award of the replay and the match
    0x79ec: "event_post",             # r0 = event id
    0x2b60: "coil_queue_pulse",       # FUN_00002b60(coil, ms, sync): the ball devices' kicks (trough up-kicker = coil 1, kick fn 0x0101bbc0)
}


def run(script, out, stop=None):
    global LAST
    m = LAST = O.boot()
    m.rtc()
    m.stub(0x6180, lambda mm: 0)
    m.hooks.append(lambda mm: mm.write32(0x37264, max(0, mm.read32(0x37264) - 1)))
    log = m.trace(CALLS)
    dumps = {}
    adj = {}                                      # `adj N V` lines of the script: adj_get (0xe90) answers V for adjustment N

    def adj_hook(mu, address, size, ud):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_PC
        n = mu.reg_read(UC_ARM_REG_R0) & 0xffff
        if n in adj:
            mu.reg_write(UC_ARM_REG_R0, adj[n])
            mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
    from unicorn import UC_HOOK_CODE
    m.mu.hook_add(UC_HOOK_CODE, adj_hook, begin=0xe90, end=0xe90)
    seen = {}

    def coil_pending(mm):
        """FUN_000028f4(coil, handle, 1) = the pulse `handle` is still queued or firing. The coil IRQ (0x12070) is not run by the harness, so a
        pulse is answered as pending for 4 ticks (about 65 ms, the longest ball-device pulse is 64 ms, ROM 0x0101bbc0 event 9) after it was first asked about."""
        from unicorn.arm_const import UC_ARM_REG_R1
        h = mm.mu.reg_read(UC_ARM_REG_R1)
        first = seen.setdefault(h, mm.ticks)
        return 1 if mm.ticks - first < 4 else 0
    m.stub(0x28f4, coil_pending)
    for n in (18, 19, 20, 21):
        m.set_switch(n, True)           # trough_switches() below keeps them in step with the balls in play
    m.tick(900)                                   # boot, attract, the start-up lock-out
    t0 = m.ticks
    held = set()
    marks = []

    def advance(seconds):
        m.tick(max(1, round(seconds / TICK)))

    def pulse(n, ticks=4):
        m.set_switch(n, True)
        m.tick(ticks)
        if n not in held:
            m.set_switch(n, False)
            m.tick(1)
    ejected = {"seen": 0, "todo": []}
    trough = {"n": 4}                              # balls in the trough: the n switches nearest the kicker (21, 20, 19, 18) are closed

    def trough_switches(mm):
        for k in range(4):
            mm.set_switch(21 - k, k < trough["n"])

    def eject_watch(mm):
        """The trough up-kicker (coil 1, FUN_00002b60 queued by the ball device 1 kick 0x0101bbc0) fired: a ball leaves the trough (the next one rolls to the kicker), rolls to the shooter lane (23 closes a second
        later) and is plunged (23 opens again) until `drain` puts a ball back in the trough (several balls in play for a multiball)."""
        n = sum(1 for e in log if e[1] == "coil_queue_pulse" and e[2] == 1)
        if n > ejected["seen"]:
            ejected["seen"] = n
            if trough["n"] > 0:
                trough["n"] -= 1
                mm.set_switch(21, False)           # the kicker position is empty for a moment
                ejected["todo"] = [(mm.ticks + 30, 21, None), (mm.ticks + 60, 23, True), (mm.ticks + 140, 23, False)]
        for item in list(ejected["todo"]):
            if mm.ticks >= item[0]:
                if item[1] == 21:
                    trough_switches(mm)
                else:
                    mm.set_switch(item[1], item[2])
                ejected["todo"].remove(item)
    m.hooks.append(eject_watch)
    gi = {"v": None}

    def gi_watch(mm):
        """The GI relay shadow (RAM 0x3c758, bit 0 = GI off, written to the register by the IO interrupt 0x133e8, which the harness does not run)."""
        v = mm.mu.mem_read(0x3c758, 1)[0]
        if v != gi["v"]:
            gi["v"] = v
            log.append((mm.ticks, "gi_shadow", v, 0, 0, 0, 0))
    m.hooks.append(gi_watch)
    watch = {}                                    # the RAM watch list of the scenario (states_watch.tsv / sos_watch.tsv: name hexaddr size), logged as "var:NAME" on change
    wl = os.path.join(os.path.dirname(os.path.abspath(script)), "sos_watch.tsv" if "sos" in os.path.basename(script) else "states_watch.tsv")
    if "traces" in script and os.path.exists(wl):
        for line in open(wl):
            f = line.split()
            if len(f) >= 3 and not f[0].startswith("#"):
                watch[f[0]] = (int(f[1], 16), int(f[2]), None)

    def var_watch(mm):
        for name, (a, sz, old) in list(watch.items()):
            v = int.from_bytes(bytes(mm.mu.mem_read(a, sz)), "little")
            if v != old:
                watch[name] = (a, sz, v)
                log.append((mm.ticks, "var:" + name, v, 0 if old is None else old, 0, 0, 0))
    if watch:
        m.hooks.append(var_watch)
    from unicorn import UC_HOOK_CODE as _HC
    halted = {"v": False}

    def halt_hook(mu, address, size, ud):
        """0x10ce8: the slam halt loop the watchdog resets (PinMAME needs a reset here, the harness just stops)."""
        if not halted["v"]:
            halted["v"] = True
            log.append((m.ticks, "slam_halt_loop", 0, 0, 0, 0, 0))
        mu.emu_stop()
    m.mu.hook_add(_HC, halt_hook, begin=0x10ce8, end=0x10ce8)
    for line in open(script, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cmd, _, arg = line.partition(" ")
        now = (m.ticks - t0) * TICK
        if stop is not None and now > stop:
            break
        if cmd == "start":
            players = max(1, int(arg or 1))
            for _ in range(max(4, 3 * players)):  # coins (3 per player, as the reference script), then one START press per player 0.93 s apart
                pulse(129, 12)
                m.tick(12)
            m.tick(100)
            for i in range(players):
                pulse(16, 10)
                if i < players - 1:
                    m.tick(max(1, round(0.93 / TICK) - 11))
        elif cmd in ("dump_events", "dump_rules"):    # the hook and rule lists the ROM's init code built in RAM (read from RAM, no emulator)
            r32 = m.read32
            if cmd == "dump_events":                  # 0x3e3a0[id] -> node {fn u32, prio u8 +4, next +8}, event_hook_add 0x7944
                lst = []
                for ev_id in range(0x6d):
                    h, order = r32(0x3e3a0 + 4 * ev_id), 0
                    while h:
                        lst.append({"event": ev_id, "order": order, "fn": "0x%x" % r32(h), "prio": m.mu.mem_read(h + 4, 1)[0]})
                        h, order = r32(h + 8), order + 1
                dumps["event_hook"] = {"t": round((m.ticks - t0) * TICK, 4), "rows": lst}
            else:                                     # 0x3e560[list] -> node {obj, next +4}; obj {fn, prio<<24 | p6<<16 | mode_mask, vtable, cond, u16 id +16}
                lst = []
                for li in range(6):
                    h, order = r32(0x3e560 + 4 * li), 0
                    while h:
                        o, w = r32(h), r32(r32(h) + 4)
                        lst.append({"list": li, "order": order, "obj": "0x%x" % o, "vtable": "0x%x" % r32(o + 8), "fn": "0x%x" % r32(o),
                                    "mode_mask": "0x%x" % (w & 0xffff), "p6": (w >> 16) & 0xff, "prio": w >> 24, "cond": "0x%x" % r32(o + 12),
                                    "id": r32(o + 16) & 0xffff})
                        h, order = r32(h + 4), order + 1
                dumps["rule"] = {"t": round((m.ticks - t0) * TICK, 4), "rows": lst}
        elif cmd == "adj":
            n, v = arg.split()[:2]
            adj[int(n)] = int(v)
        elif cmd == "pokeat":                     # pokeat PC ADDR VALUE SIZE: write VALUE (decimal) at ADDR each time PC is reached
            pc, a, v, sz = arg.split()[:4]
            def poke_hook(mu, address, size, ud, a=int(a, 16), v=int(v), sz=int(sz)):
                mu.mem_write(a, (v & ((1 << (8 * sz)) - 1)).to_bytes(sz, "little"))
            m.mu.hook_add(UC_HOOK_CODE, poke_hook, begin=int(pc, 16), end=int(pc, 16))
        elif cmd == "wait":
            advance(float(arg))
        elif cmd == "mark":
            marks.append((m.ticks, arg))
            log.append((m.ticks, "mark:" + arg, 0, 0, 0, 0, 0))
        elif cmd == "poke":
            parts = arg.split()
            if len(parts) == 3:                   # poke ADDR VALUE SIZE: VALUE decimal, SIZE bytes little endian (the score of the 4-player scenario)
                m.mu.mem_write(int(parts[0], 16), (int(parts[1]) & ((1 << (8 * int(parts[2]))) - 1)).to_bytes(int(parts[2]), "little"))
            else:
                m.mu.mem_write(int(parts[0], 16), bytes([int(parts[1], 16) & 0xff]))
        elif cmd == "button":                     # button start 150 / button coin 150: the switch held for that many ms (start = 16, coin = 129 as in `start`)
            name, _, ms = arg.partition(" ")
            if name in ("start", "coin", "tilt", "slam", "back", "minus", "plus", "select"):      # tilt bob = dedicated D17 (switch 145), slam = D18 (146)
                pulse({"start": 16, "coin": 129, "tilt": 145, "slam": 146, "back": 149, "minus": 150, "plus": 151, "select": 152}[name], max(1, round(float(ms or 150) / 1000 / TICK)))
        elif cmd == "hit":
            held.discard(int(arg))
            pulse(int(arg))
            if int(arg) == 11:                    # the VUK holds its ball until `release`
                held.add(11)
                m.set_switch(11, True)
        elif cmd == "release":
            held.discard(int(arg))
            m.set_switch(int(arg), False)
        elif cmd == "drain":                      # a ball rolls back into the trough: switch 22 (jam) closes for a second, then it settles (one more ball in the trough)
            m.set_switch(22, True)
            m.tick(60)
            m.set_switch(22, False)
            trough["n"] = min(4, trough["n"] + 1)
            trough_switches(m)
            m.tick(2)
    if dumps:
        with open(out.replace(".jsonl", "_lists.json"), "w", encoding="utf-8") as f:
            json.dump(dumps, f)
    with open(out, "w", encoding="utf-8") as f:
        for tick, name, r0, r1, r2, r3, caller in log:
            f.write(json.dumps({"t": round((tick - t0) * TICK, 4), "ev": name, "r0": r0, "r1": r1,
                                "caller": "0x%x" % caller}) + "\n")
    return log


if __name__ == "__main__":
    args = sys.argv[1:]
    stop = float(args[args.index("--stop") + 1]) if "--stop" in args else None
    run(args[0], args[1], stop)

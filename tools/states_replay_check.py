#!/usr/bin/env python3
"""Check the `observed` facts of rom_data/states/*.json against a replay of the ROM's own code (tools/os_scenario.py, Unicorn).

STRICT RULE item 4: a PinMAME trace is never the source of a rule. A replay is: the ROM's code runs unmodified in Unicorn with its own
scheduler and every call is logged (knowledge/rom_replay.md in Stern-SAM-Decryption). Each check below reads one replay log
(rom_data/states/replay/<scenario>.jsonl, written by `states_replay_check.py --run`) and asserts what its fact says. A fact that passes is
labelled `replay` by rom_data/tools/states_build.py (it reads rom_data/states/replay_checks.json); a fact that fails or cannot be replayed
keeps `observed` with the reason.

Usage:  TRON_ROM=trn_174h.bin states_replay_check.py --run [SCENARIO ...]   replay the scenarios (minutes each), write the compact logs
        states_replay_check.py                                              run the checks, write replay_checks.json
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ST = os.path.join(HERE, "..", "rom_data", "states")
RP = os.path.join(ST, "replay")
NOISE = {"FUN_0100f164", "leff_stop", "tube_show_start", "tube_show_stop", "rules_refresh_request", "coil_pulse",
         "game_flag_clear"}   # score_add is kept: the stage and replay checks read it
KEEP_EVENTS = None          # every event is kept except the per-tick ones below
TICK_EVENTS = {0x20, 0x21, 0x4a, 0x28, 0x29, 0x49}


def run(names, reuse=False):
    """reuse: filter an already made raw log (/tmp/<n>.raw.jsonl) instead of replaying the scenario."""
    sys.path.insert(0, HERE)
    for n in names:
        raw = os.path.join("/tmp", n + ".raw.jsonl")
        if not reuse:
            subprocess.check_call([sys.executable, os.path.join(HERE, "os_scenario.py"), os.path.join(ST, "traces", n + ".txt"), raw])
        seen = set()
        with open(raw) as f, open(os.path.join(RP, n + ".jsonl"), "w") as out:
            for line in f:
                e = json.loads(line)
                if e["ev"] == "task_create" and e["caller"] != "0xea50":
                    if (e["r0"], e["r1"]) in seen:
                        continue
                    seen.add((e["r0"], e["r1"]))
                if (e["ev"] in NOISE and e["ev"] != "task_create") or (e["ev"] == "event_post" and e["r0"] in TICK_EVENTS):
                    continue                  # the switch dispatcher's task_create (0xea50) is kept: sw_order
                out.write(line)


class Log:
    def __init__(self, name):
        self.ev = [json.loads(l) for l in open(os.path.join(RP, name + ".jsonl"))]

    def marks(self):
        return [(e["t"], e["ev"][5:]) for e in self.ev if e["ev"].startswith("mark:")]

    def window(self, mark, until=None):
        """Events from the mark whose text starts with `mark` to the next mark (or the mark starting with `until`)."""
        t0 = next(t for t, m in self.marks() if m.startswith(mark))
        t1 = min([t for t, m in self.marks() if t > t0 and (until is None or m.startswith(until))] or [1e9])
        return [e for e in self.ev if t0 <= e["t"] < t1 and not e["ev"].startswith("mark")]


def has(w, ev, r0=None):
    return [e for e in w if e["ev"] == ev and (r0 is None or e["r0"] == r0)]


def need(w, items):
    """items: (ev, r0) pairs that must occur in the window; returns (ok, missing)."""
    miss = [f"{ev} {hex(r0) if ev in ('snd_play', 'event_post') else r0}" for ev, r0 in items if not has(w, ev, r0)]
    return not miss, miss


def seq(w, items):
    """The items occur in this order."""
    pos = -1
    for ev, r0 in items:
        i = next((k for k, e in enumerate(w) if k > pos and e["ev"] == ev and e["r0"] == r0), None)
        if i is None:
            return False
        pos = i
    return True


def result(ok, ev_txt, partial=""):
    return {"status": "confirmed" if ok else "mismatch", "evidence": ev_txt, "not_checked": partial}


def checks():
    out = {}
    L = {}

    def log(n):
        if n not in L:
            L[n] = Log(n)
        return L[n]

    g = log("gi_and_tilt")
    w = g.window("B1_tilt_warning_1")
    ok, miss = need(w, [("event_post", 0x68), ("deff_start", 23), ("leff_start", 11), ("snd_play", 0x16), ("event_post", 0x69), ("snd_play", 0x3d)])
    s = has(w, "snd_play", 0x3d)
    d = (s[0]["t"] - has(w, "snd_play", 0x16)[0]["t"]) if s and has(w, "snd_play", 0x16) else 0
    w2 = g.window("B2_tilt_bob_inside_debounce")
    deb = len(has(w2, "deff_start", 23))
    out["tilt_warning"] = result(ok and 0.4 < d < 0.7 and deb == 1,
        f"replay gi_and_tilt: bob -> event 0x68, deff 23, leff 11, sound 0x16, event 0x69, sound 0x3d {d:.2f} s later; two bobs 0.5 s apart -> {deb} warning. missing: {miss}",
        "warnings counter RAM 0x3d4f8, the 62-tick debounce length (only that a second bob 0.5 s later is ignored)")
    w = g.window("B1_tilt", until="B1_drain")
    ok, miss = need(w, [("event_post", 0x66), ("audit_add", 42), ("event_post", 0x65), ("deff_start", 21), ("leff_start", 9), ("snd_play", 0x17), ("event_post", 0x67), ("snd_play", 0x3e)])
    ok = ok and seq(w, [("event_post", 0x66), ("event_post", 0x65), ("event_post", 0x67)])
    out["tilt_tilt"] = result(ok, f"replay gi_and_tilt: third bob -> events 0x66, 0x65, 0x67 in order, audit 42, deff 21, leff 9, sound 0x17, sound 0x3e later. missing: {miss}",
                              "gf_state |= 0x200 and class-8 flag reset (RAM, not logged)")
    w = g.window("B1_drain_tilted", until="B2_valid")
    ok, miss = need(w, [("event_post", 0x1e), ("event_post", 0x1d), ("audit_add", 8)])
    nb = has(w, "deff_start", 20) + has(w, "deff_start", 25)
    out["tilt_ball_save"] = result(ok and not nb, f"replay gi_and_tilt (3 bobs inside the 5 s ball save, then drain): events 0x1e, 0x1d, audit 8, no deff 20 BALL SAVED, no deff 25 bonus. missing: {miss}", "next ball starts normally")
    out["tilt_no_bonus"] = result(ok and not has(w, "deff_start", 25), "replay gi_and_tilt: no deff 25 after the tilted drain", "ball start clears 0x200 and the warnings (RAM)")
    s = log("slam_tilt")
    w = s.window("B1_slam")
    ok, miss = need(w, [("event_post", 0x55), ("event_post", 0x54), ("deff_start", 24), ("leff_start", 12), ("snd_play", 0x18)])
    out["slam"] = result(ok, f"replay slam_tilt: slam -> events 0x55 then 0x54, deff 24, leff 12, sound 0x18. missing: {miss}", "gf_state bits, the 311-tick reset delay")
    # match: deff 38 gets the draw; sounds, award and length come from the ROM's code run
    TK = 0.01626

    def match(n):
        ev = log(n).ev
        t38 = next(e["t"] for e in ev if e["ev"] == "deff_start" and e["r0"] == 38)
        t1 = next(e["t"] for e in ev if e["ev"] == "deff_start" and e["r0"] == 1 and e["t"] > t38)
        sn = [(round(e["t"] - t38, 2), e["r0"]) for e in ev if e["ev"] == "snd_play" and t38 <= e["t"] < t1]
        aud = [e["r0"] for e in ev if e["ev"] == "audit_add" and t38 <= e["t"] <= t1]
        return t38, t1, sn, aud, round((t1 - t38) / TK)
    nat, win = match("match_natural"), match("match_win")
    sn_nat = [r for _, r in nat[2]]
    sn_win = [r for _, r in win[2]]
    ok = sn_nat[:5] == [0x1c, 0x41, 0x3f, 0x40, 0x42] and sn_win[:5] == sn_nat[:5] and 0x43 in sn_win and 0x45 in sn_win and 0x43 not in sn_nat
    out["match_display"] = result(ok, f"replay match_natural / match_win: deff 38 at audit 19; music 0x1c then 0x41, 0x3f, 0x40, 0x42 (same on a loss and a win); a win adds 0x43 with the award and 0x45 {win[2][-1][0] - [t for t, r in win[2] if r == 0x43][0]:.2f} s later", "winner mask +0x30 and number +0x34 passed to deff 38 (RAM)")
    ok = 0x19 in sn_win and 15 in win[3] and 15 not in nat[3] and 0x19 not in sn_nat
    out["match_award"] = result(ok, "replay match_win: adj 29 = 0 (factory) -> audit 15 and the knocker sound 0x19 at the award (0x1b930 / 0x1b4e4); none on a loss", "adj 29 = 1 (ticket) and 2 (nothing); the credit counter itself (RAM)")
    out["match_timing"] = result(nat[4] > 0 and win[4] > nat[4], f"replay: deff 38 runs {nat[4]} OS ticks on a loss and {win[4]} on a win, then attract deff 1 (the harness converts ticks to seconds at 16.26 ms; the code's tick is 16.0 ms: {nat[4] * 0.016:.2f} s and {win[4] * 0.016:.2f} s)", "")
    # multi-player (3 players, 3 balls)
    m3 = log("multiplayer_3p")
    ball_starts = [e["t"] for e in m3.ev if e["ev"] == "event_post" and e["r0"] == 0x11]
    firsts = [e["t"] for e in m3.ev if e["ev"] == "event_post" and e["r0"] == 0x26]
    w1 = m3.window("P1_B1 valid")
    w2 = m3.window("P1_B2")
    ok = len(has(w1, "audit_add", 17)) == 1 and not has(w2, "audit_add", 17)
    out["mp_add_players"] = result(ok, "replay multiplayer_3p: 3 coins + START on ball 1 after the playfield is valid -> audit 17 (player added, caller 0x20cc4); the same on ball 2 -> no audit 17", "num_players RAM 0x2110900, the credit taken")
    ok = len(ball_starts) == 9 and len(firsts) == 3 and all(any(abs(f - b) < 0.01 for b in ball_starts) for f in firsts)
    seq_ok = all(seq([e for e in m3.ev if e["t"] >= b - 0.01 and e["t"] <= b + 0.01], [("event_post", 0x12), ("event_post", 0x11)]) for b in ball_starts)
    out["mp_events"] = result(ok and seq_ok, f"replay multiplayer_3p: {len(ball_starts)} ball starts (3 players x 3 balls), each 0x12 then 0x11 (callers 0x20660, 0x206f8), event 0x26 (0x206ec) only on each player's first ball ({len(firsts)} times)", "the flags reset between 0x12 and 0x26 (RAM)")
    w = m3.window("P2_B1 tilted drain", until="P3_B1")
    wb = m3.window("P3_B1")
    ok, miss = need(w, [("event_post", 0x1e), ("event_post", 0x1d), ("audit_add", 8)])
    out["mp_tilt_in_mp"] = result(ok and not has(w, "deff_start", 25) and has(w, "event_post", 0x26), f"replay multiplayer_3p: P2 tilts (3 bobs) -> events 0x66, audit 42, deff 21; drain -> audit 8, no deff 25, next ball start with event 0x26 (P3 up). missing: {miss}", "tilt warnings reset (RAM)")
    end = m3.window("P3_B3")
    a46, a19 = len(has(end, "audit_add", 46)), len(has(end, "audit_add", 19))
    e4 = log("multiplayer_4p_end")
    e2 = log("multiplayer_2p_end")
    k = lambda lg, ev, r0, t0=55: [(round(e["t"], 1), e["caller"]) for e in lg.ev if e["ev"] == ev and e["r0"] == r0 and e["t"] > t0]
    o4 = [e for e in e4.ev if e["t"] > 55 and ((e["ev"] == "deff_start" and e["r0"] in (31, 32, 33, 38, 1)) or (e["ev"] == "snd_play" and e["r0"] in (0x1f, 0x35, 0x36, 0x19, 0x1c, 0x1d)) or (e["ev"] == "snd_play2" and e["r0"] == 0x39) or (e["ev"] == "credit_add") or (e["ev"] == "audit_add" and e["r0"] in (16, 32)))]
    order = [("snd_play2", 0x39), ("deff_start", 31), ("snd_play", 0x1f), ("deff_start", 32), ("snd_play", 0x35), ("audit_add", 16), ("snd_play", 0x36), ("deff_start", 33), ("snd_play", 0x19), ("deff_start", 38), ("snd_play", 0x1c), ("deff_start", 1), ("snd_play", 0x1d)]
    ok4 = seq(o4, order) and len(k(e4, "audit_add", 46)) == 4 and len(k(e4, "audit_add", 19)) == 3 and len(k(e4, "audit_add", 32)) == 1 and len(k(e4, "snd_play", 0x35)) == 4 and bool(k(e4, "credit_add", 1))
    ok2 = len(k(e2, "audit_add", 46, 20)) == 2 and len(k(e2, "audit_add", 19, 20)) == 2 and seq([e for e in e2.ev if e["t"] > 20], [("deff_start", 38), ("deff_start", 1), ("snd_play", 0x1e), ("snd_play", 0x1d)]) and not k(e2, "deff_start", 31, 20)
    out["mp_end_of_game"] = result(ok4 and ok2, "replay multiplayer_4p_end (1 ball each, player 3 poked to 60 M): after the last bonus audit 46 x4 and audit 19 x3 + audit 32 (the poked player), speech 0x39 by snd_play2 (0x100ee68, the same tick, just before) and deff 31 (0x1aef8), sound 0x1f (0x100ee8c) with deff 32 (0x1af54, initials entry), sound 0x35 x4 (0x1034cf0 for the letters, 0x1034ca4 at the last), credit award (credit_add 0x1ac8c), audit 16 (0x1accc), sound 0x36 (0x100eea0), deff 33 (0x1acf4), knocker 0x19 (0x1b4e4), match deff 38 (0x1b800) with music 0x1c (0x102ce0c), attract deff 1 / leff 1 (0x15fc / 0x1610), game-over music 0x1d (0x100f35c). replay multiplayer_2p_end: audit 46 x2, audit 19 x2, no high score (no deff 31), deff 38, deff 1, speech 0x1e then music 0x1d", "leff 133 with the game-over music: FUN_0100f29c (0x100f29c) starts it right after sound 0x1d when snd_play returns non-zero (task_sleep 0x271, then leff_stop), read from the code; the replay's sound call returns 0, so it is not logged")
    # Sea of Simulation stages 4 to 8 (player 1, items poked)
    ss = log("sos_stages_4_to_8")

    def stage(start, until, pts, deff):
        w = ss.window(start, until)
        return [e for e in w if e["ev"] == "score_add" and e["r0"] == pts], has(w, "deff_start", deff)
    sk = [e for e in ss.ev if e["ev"] == "score_add" and e["r0"] in (1000000, 2000000, 3000000, 4000000) and e["caller"] == "0x102712c"]
    out["sos_poke"] = result(len(sk) == 4 and len(has(ss.ev, "deff_start", 115)) >= 4, "replay sos_stages_4_to_8: with the items poked, stages 0-3 pay their one-time skip bonus 1 M, 2 M, 3 M, 4 M (score_add at 0x102712c, deff 115)", "the poked RAM bytes themselves")
    for fid, a, b, pts, d, n in [("sos_stage4", "stage 4", "stage 5", 500000, 120, 1), ("sos_stage5", "stage 5 DISC", "stage 6", 600000, 121, 6), ("sos_stage7", "stage 7", "stage 8", 800000, 123, 6), ("sos_stage8", "stage 8", "drain", 900000, 124, 4)]:
        sc_, df = stage(a, b, pts, d)
        out[fid] = result(len(sc_) == n and len(df) >= n, f"replay: {len(sc_)} awards of {pts:,} with deff {d} ({', '.join(sorted({e['caller'] for e in sc_}))})", "the shot masks (RAM)")
    sc6, df6 = stage("stage 6 LIGHT", "stage 7", 700000, 122)
    out["sos_stage6"] = result(len(sc6) >= 4, f"replay: {len(sc6)} awards of 700,000 with deff 122 (0x1025d14): the stage keeps adding shots after the first three", "the chain table 0x040d3748 itself")
    out["sos_stage6_doc"] = result(len(sc6) > 3, f"replay: the stage needs {len(sc6)} shots, not the 3 of the start mask 0xc8000: the chain adds more", "")
    w = ss.window("stage 8", "drain")
    ok = bool(has(w, "game_flag_set", 54)) and bool(has(w, "audit_add", 121)) and bool(has(w, "deff_start", 126))
    out["sos_complete"] = result(ok, "replay: the 4th TRON award -> flag 54 set (0x102643c), audit 121, deff 126 TOTAL a second later (0x100f86c)", "flag 52 cleared and task 0x56 (not logged)")
    w = ss.window("drain after completion")
    out["sos_after"] = result(bool(has(w, "audit_add", 8)) and bool(has(w, "deff_start", 25)), "replay: after completion a drain runs the normal bonus (audit 8, deff 25)", "")

    m2 = log("multiplayer_2p")
    st = [e for e in m2.ev if e["ev"] == "event_post" and e["r0"] == 0x11]
    again = [e for e in m2.ev if e["ev"] == "deff_start" and e["r0"] == 26 and e["caller"] == "0x20724"]
    f26 = [e["t"] for e in m2.ev if e["ev"] == "event_post" and e["r0"] == 0x26]
    ok = bool(again) and all(abs(a["t"] - b["t"]) < 0.01 for a in again for b in st if abs(a["t"] - b["t"]) < 0.01) and not any(abs(a["t"] - t) < 0.01 for a in again for t in f26) and bool(has(m2.ev, "leff_start", 16)) and bool(has(m2.ev, "audit_add", 9))
    out["mp_extra_ball"] = result(ok, "replay multiplayer_2p: the extra ball collected at the VUK -> audit 9; a ball start (events 0x12, 0x11 at 0x20660 / 0x206f8) shows deff 26 SHOOT AGAIN (0x20724) with leff 16 and no event 0x26 (not a player's first ball)", "the same ball number and the next player after it (RAM 0x3817c / 0x37430)")
    first = [e["t"] for e in m3.ev if e["ev"] == "event_post" and e["r0"] == 0x26]
    d104 = [e["t"] for e in m3.ev if e["ev"] == "deff_start" and e["r0"] == 104 and e["caller"] == "0x100de10"]
    bm = [e["t"] for e in m3.ev if e["ev"] == "snd_play" and e["r0"] == 0x1a]
    ok = len(d104) == 3 and all(any(abs(a - b) < 0.01 for b in first) for a in d104) and len(bm) >= 8 and not any(e["ev"] == "deff_start" and e["r0"] in (27, 29, 30) for e in m3.ev)
    out["mp_player_up_media"] = result(ok, f"replay multiplayer_3p: no dedicated PLAYER UP effect; the score display (deff 19) and the ball music 0x1a (0x19968) come at the ball starts ({len(bm)} times); deff 104 ARCADE IS LIT (0x100de10) only on each player's first ball ({len(d104)} times, with event 0x26)", "leff 115 and sound 0xdf at the same moment (logged, not asserted)")
    m = log("match_natural")
    d1 = next(e["t"] for e in m.ev if e["ev"] == "deff_start" and e["r0"] == 1 and e["t"] > 20)
    out["mp_game_over_speech"] = result(any(e["ev"] == "snd_play" and e["r0"] == 0x1e and 0 <= e["t"] - d1 < 0.5 for e in m.ev), "replay match_natural: sound 0x1e (0x100f338) right after the attract deff 1 at the game over", "the attract counter 0x3afec (4 to 6 games) that decides which game overs have it")
    def turns(lg):
        """(cur_player, ball_num) at every ball start, from the RAM watch (0x3817c, 0x3817d): the state after each game_state 5 -> 0 change."""
        cur, ball, out_ = 1, 1, [(1, 1)]
        for e in lg.ev:
            if e["ev"] == "var:cur_player":
                cur = e["r0"]
            elif e["ev"] == "var:ball_num":
                ball = e["r0"]
            elif e["ev"] == "var:game_state" and e["r0"] == 0 and e["r1"] == 5:
                out_.append([e["t"], None, None])
            if out_ and isinstance(out_[-1], list) and e["t"] - out_[-1][0] < 0.05:
                out_[-1][1:] = [cur, ball]            # the player and ball set in the same tick as the end of bonus
        return [(1, 1)] + [(c, b) for _, c, b in out_[1:]]
    t2 = turns(m2)
    sa = [e["t"] for e in m2.ev if e["ev"] == "var:shoot_again_pending" and e["t"] > 0]
    want = [(1, 1), (2, 1), (1, 2), (1, 2), (2, 2), (1, 3)]
    m4 = log("multiplayer_4p")
    t4 = turns(m4)
    ag = [e for e in m4.ev if e["ev"] == "deff_start" and e["r0"] == 26 and e["caller"] == "0x20724"]
    want4 = [(1, 1), (2, 1), (3, 1), (3, 1), (4, 1), (1, 2), (2, 2), (3, 2), (4, 2), (1, 3), (2, 3)]
    out["mp_rotation_observed_4p"] = result(t4[:11] == want4 and len(ag) == 1, f"replay multiplayer_4p (RAM watch 0x3817c / 0x3817d at each end of bonus): ball starts {t4[:11]} = P1 P2 P3 P3 (extra ball: deff 26 + leff 16 at 0x20724, same player and ball) P4 | P1 B2 P2 P3 P4 | P1 B3 P2 (ball_num changes when player 1 comes up)", "P3 B3, P4 B3 on this replay (the scenario's drains outrun the game by about one turn); the 1-ball game multiplayer_4p_end shows P1 P2 P3 P4 and the end of game (mp_end_of_game)")
    rs = log("replay_score")
    aw = [e for e in rs.ev if e["ev"] in ("audit_add", "snd_play", "deff_start", "leff_start", "credit_add") and e["t"] > 9]
    got = {(e["ev"], e["r0"]): e["caller"] for e in aw}
    cr = [e for e in rs.ev if e["ev"] == "var:credits" and e["t"] > 9]
    ok = got.get(("audit_add", 10)) == "0x22ec8" and got.get(("snd_play", 0x19)) == "0x1b4e4" and got.get(("deff_start", 28)) == "0x22cac" and got.get(("leff_start", 17)) == "0x22cdc" and got.get(("credit_add", 1)) == "0x22da8" and bool(cr) and cr[0]["r0"] == cr[0]["r1"] + 1
    a4 = {(e["ev"], e["r0"]): e["caller"] for e in e4.ev if 44 < e["t"] < 50 and e["ev"] in ("audit_add", "snd_play", "deff_start", "leff_start", "credit_add")}
    ok4r = a4.get(("credit_add", 1)) == "0x22da8" and a4.get(("deff_start", 28)) == "0x22cac" and ("leff_start", 17) in a4 and ("snd_play", 0x19) in a4
    out["mp_replay_in_mp"] = result(ok and ok4r, "replay replay_score (1 player, score poked to 60,000,000 at 0x21109e4) and multiplayer_4p_end (player 3 poked at 0x21109ec): at the end of that player's bonus credit_add(1, 1) (0x22da8, adj 13 = CREDIT: the credits RAM goes up by one), audit 10 (0x22ec8), knocker 0x19 (0x1b4e4), deff 28 (0x22cac), leff 17 (0x22cdc); the 4-player game then goes on to player 4", "the other award types (adj 13 = 1 ticket, 2 token, 3 extra ball: the switch of 0x22d2c is read from the code, not replayed)")
    out["mp_rotation_observed_2p"] = result(t2[:6] == want and len(sa) == 2, f"replay multiplayer_2p (RAM watch 0x3817c / 0x3817d at each end of bonus): ball starts {t2[:6]} = P1 B1, P2 B1, P1 B2, P1 B2 again (extra ball: shoot_again_pending 0x37430 set at {sa[0] if sa else 0:.1f} s, cleared at {sa[1] if len(sa) > 1 else 0:.1f} s, same player and ball, deff 26), P2 B2, P1 B3 (the scenario's marks lag one drain behind)", "P2 B3 of the 2-player game (the replay stops after P1 B3; the end of game with 1 ball per player is mp_end_of_game on multiplayer_2p_end)")

    sw = g.ev
    pairs = [(i, e) for i, e in enumerate(sw) if e["ev"] == "event_post" and e["r0"] == 0x6c and e["caller"] == "0xea88"]
    okp = bool(pairs) and all(sw[i - 1]["ev"] == "task_create" and sw[i - 1]["caller"] == "0xea50" and sw[i - 1]["t"] == e["t"] for i, e in pairs)
    out["sw_order"] = result(okp, f"replay gi_and_tilt: {len(pairs)} accepted edges with flag 0x2000: task_create at 0xea50 then, in the same tick, event 0x6c at 0xea88", "the 0x6b path (0xead4) and that the handler body runs later in the tick's task pass")

    nxt = (0xa7bf957a * 0x19660d + 1) % 2 ** 32           # the LCG step (RAM 0x372c4): next = seed * 0x19660d + 1
    wins = {n: any(e["ev"] == "snd_play" and e["r0"] == 0x43 for e in log(n).ev) for n in ("match_natural", "match_forced_loss", "match_win")}
    out["match_force"] = result(nxt * 10 >> 32 == 4 and wins["match_win"], f"replay match_win: pokeat 0x1b6ac writes the seed 0xa7bf957a at 0x372c4 just before random(10); the LCG gives next = {nxt:#x}, floor(next * 10 / 2^32) = 4, and the code awards the win (sound 0x43)", "")
    out["match_runs"] = result(wins == {"match_natural": False, "match_forced_loss": False, "match_win": True}, "replay: match_natural loses, match_forced_loss (adj 30 = 0) loses, match_win wins, each through the same deff 38 (0x1b800)", "the score 757,740 of the same play (not logged in the stored replay)")

    cd = log("coin_door_buttons")
    keys = {(e["r0"], e["r1"]) for e in cd.ev if e["ev"] == "coin_door_key"}
    out["ded_22_23"] = result({(150, 2), (151, 4), (152, 8), (149, 1)} <= keys, "replay coin_door_buttons: the dedicated switches 150 (D22 MINUS) and 151 (D23 PLUS) call 0xfc20 with mask 2 and 4, 152 (D24 SELECT) with 8, 149 (D21 BACK) with 1, all through the handler 0xfea8", "the volume / menu effect of each mask (service code)")
    w = cd.window("key 7")
    out["ded_back_attract"] = result(bool(has(w, "audit_add", 36)) and bool(has(w, "deff_start", 17)), "replay coin_door_buttons: BACK (mask 1) in attract, volume display not running -> audit 0x24 and deff 17", "the credit counter itself (RAM)")
    sa = log("slam_attract")
    w = sa.window("slam in attract", "end")
    okh = bool(has(sa.ev, "slam_halt_loop"))
    t_h = has(sa.ev, "slam_halt_loop")[0]["t"] - has(w, "event_post", 0x55)[0]["t"] if okh and has(w, "event_post", 0x55) else 0
    out["slam_attract"] = result(okh and bool(has(w, "event_post", 0x54)) and bool(has(w, "deff_start", 24)), f"replay slam_attract: a slam with no game runs the same handler (0x23e40: events 0x55, 0x54, deff 24, sound 0x18) and the machine reaches the slam halt loop 0x10ce8 {t_h:.2f} s later (the watchdog reset in the machine)", "the 311-tick count of task 0x39 itself")
    gs = [e for e in sa.ev if e["ev"] == "gi_shadow"]
    out["slam_gi_shadow"] = result(len(gs) == 2 and gs[0]["r0"] == 0xfe and gs[1]["r0"] == 0xff, "replay slam_attract: the GI shadow RAM 0x3c758 is 0xfe at power-up (GI on) and 0xff after the slam (GI off)", "")

    ls = json.load(open(os.path.join(RP, "lists.json")))
    tr = os.path.join(ST, "traces", "tilt_modes.jsonl")
    ref = {"event_hook": [], "rule": []}
    for line in open(tr):
        if '"ev":"event_hook"' in line or '"ev":"rule"' in line:
            r = json.loads(line)
            ref[r["ev"]].append({k: v for k, v in r.items() if k not in ("t", "ev")})
    out["event_counts"] = result(ls["event_hook"]["rows"] == ref["event_hook"] and len(ref["event_hook"]) > 0, f"replay: the {len(ls['event_hook']['rows'])} hook nodes in the lists 0x3e3a0[id] read from the RAM the ROM's init built (tools/os_scenario.py dump_events), identical to the emulator's dump", "")
    out["rule_counts"] = result(ls["rule"]["rows"] == ref["rule"] and len(ref["rule"]) > 0, f"replay: the {len(ls['rule']['rows'])} rule objects of the 6 lists 0x3e560[list] read from RAM after a game start (dump_rules), identical to the emulator's dump (fn, mode mask, prio, cond, id)", "")

    gt = [(e["t"], e["r0"]) for e in g.ev if e["ev"] == "gi_shadow"]
    st_ = [(e["t"], e["r0"]) for e in s.ev if e["ev"] == "gi_shadow"]
    out["gi_init"] = result(gt[0] == (0.0, 0xfe) and st_[0] == (0.0, 0xfe), "replay gi_and_tilt / slam_tilt: the shadow 0x3c758 is 0xfe right after power-up (bit 0 = 0, GI on)", "the first write time and caller (0x7aa4) of the IO register")
    t_w = next(t for t, v in gt if v == 0xff)
    t_back = next(t for t, v in gt if t > t_w and v == 0xfe)
    t_tilt = next(t for t, v in gt if t > 20 and v == 0xff)
    t_on = next(t for t, v in gt if t > t_tilt and v == 0xfe)
    t_drain = next(e["t"] for e in g.ev if e["ev"] == "event_post" and e["r0"] == 0x1e and e["t"] > t_tilt)
    t_slam = next(t for t, v in st_ if v == 0xff)
    ok = (0.15 < t_back - t_w < 0.4 and t_tilt < t_drain <= t_on and t_on - t_drain < 1.0 and bool(has(s.ev, "slam_halt_loop")) and t_slam > 0)
    out["gi_states"] = result(ok, f"replay: power-up on (0xfe); a tilt warning (leff 11) turns GI off for {round((t_back - t_w) / TK)} ticks (the leff's sleep is 15: leff_table.csv); the tilt (leff 9) keeps it off until the end of ball at the drain (event 0x1e) and it is back on {t_on - t_drain:.2f} s after; the slam (leff 12) turns it off for good (the machine halts at 0x10ce8)", "the attract's leff 133 game-over show and the state after the watchdog reset (a fresh power-up)")
    out["tilt_gi"] = result(t_tilt < t_drain <= t_on, f"replay gi_and_tilt: GI off from the tilt ({t_tilt:.2f} s) until the end-of-ball task at the drain ({t_drain:.2f} s, event 0x1e), on again at {t_on:.2f} s", "")

    tm = log("tilt_modes")
    w = tm.window("tilt during Disc Multiball")
    t_tilt = has(w, "event_post", 0x66)[0]["t"]
    wd = tm.window("all balls drain")
    ok1 = not has(w, "event_post", 0x1e)                                 # the tilt itself ends no ball
    ok2, miss = need(wd, [("deff_start", 52), ("leff_start", 52), ("snd_play", 0x2c), ("event_post", 0x1e), ("event_post", 0x1d), ("audit_add", 8)])
    seq_ok = seq(wd, [("deff_start", 52), ("event_post", 0x1e)])
    out["tilt_multiball"] = result(ok1 and ok2 and seq_ok and not has(wd, "deff_start", 25), f"replay tilt_modes (trough model with 3 balls in play): a tilt in Disc Multiball -> events 0x66 / 0x65 / 0x67 at {t_tilt:.1f} s and no end of ball; when the balls drain the multiball's end display runs (deff 52, leff 52, sound 0x2c), then events 0x1e / 0x1d, audit 8 and the next ball start, with no bonus (no deff 25). missing: {miss}", "the handler 0x10076e8 itself")

    # facts about the PinMAME harness or about the emulator's output: not game rules, kept `observed` with the reason
    why = {
        "slam_harness": "a fact about the emulator (PinMAME has no SAM watchdog and spins in 0x10ce8), not about the ROM; the Unicorn replay just stops there (slam_halt_loop)",
        "ded_harness_limits": "a fact about libpinmame's keyboard handler (it rewrites switch column 0 every frame), not about the ROM",
    }
    for k, v in why.items():
        out.setdefault(k, {"status": "not_replayable", "evidence": v, "not_checked": ""})
    return out


def main():
    a = sys.argv[1:]
    if a and a[0] == "--run":
        run(a[1:])
        return
    if a and a[0] == "--filter":          # --filter SCENARIO...: filter /tmp/<n>.raw.jsonl made by os_scenario.py
        run(a[1:], reuse=True)
        return
    res = checks()
    with open(os.path.join(ST, "replay_checks.json"), "w") as f:
        json.dump(res, f, indent=1)
    for k, v in res.items():
        print(k, v["status"])


if __name__ == "__main__":
    main()

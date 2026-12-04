#!/usr/bin/env python3
"""
signal_finder.py - pick your remote's signal out of a noisy 433 MHz band.

Part of the ECE337 Pi signal multi-tool. Companion to subghz_capture_replay.py.

The problem: the 433 MHz ISM band is crowded, so a raw capture is full of
signals and noise and you can't tell which burst is your remote. This tool uses
the two things that make YOUR remote identifiable:

  1. It only transmits when you press it.
  2. When you hold the button it sends the SAME frame several times in a row.

So it captures a window while you hold the button, splits the stream into bursts
(separated by quiet gaps), groups bursts that look alike, and reports the group
that REPEATS - that cluster is almost certainly your remote. It writes the
cleanest representative burst to a file you can replay directly.

ETHICS / SCOPE: same as the rest of the project - only devices a team member
owns, in the contained lab.

Usage:
    # Hold your remote near the antenna and keep pressing during the window:
    python3 signal_finder.py scan mycode.json [--freq 433.92] [--seconds 6]

    # Then replay the winner with the existing tool:
    python3 subghz_capture_replay.py replay mycode.json

Tip: if nothing clusters, try --freq 315 (check the remote's FCC label), move the
remote right up against the antenna, and press repeatedly during the window.
"""

import argparse
import json
import sys
import time

import lgpio

from cc1101 import CC1101

GDO0 = 25  # BCM -> physical pin 22

MIN_PULSE_US = 80       # drop glitches shorter than this
MAX_PULSE_US = 20000    # anything longer is a gap between bursts, not a pulse
BURST_GAP_US = 8000     # a quiet stretch >= this ends a burst
MIN_BURST_PULSES = 16   # a real remote frame has many edges; ignore tiny bursts


def open_chip():
    for chip in (0, 4):
        try:
            return lgpio.gpiochip_open(chip)
        except lgpio.error:
            continue
    print("[!] Could not open a GPIO chip (tried gpiochip0 and gpiochip4).")
    sys.exit(1)


def record_window(freq, seconds):
    """Capture every edge for `seconds`, return a list of (level, dur_us)."""
    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)
    radio.receive_mode()

    h = open_chip()
    lgpio.gpio_claim_alert(h, GDO0, lgpio.BOTH_EDGES)

    edges = []
    state = {"last_ns": None, "last_level": None}

    def on_edge(chip, gpio, level, tick_ns):
        if level > 1:
            return
        if state["last_ns"] is not None:
            dur_us = (tick_ns - state["last_ns"]) // 1000
            edges.append((state["last_level"], dur_us))
        state["last_ns"] = tick_ns
        state["last_level"] = level

    cb = lgpio.callback(h, GDO0, lgpio.BOTH_EDGES, on_edge)
    print(f"[*] Listening {seconds}s on {freq} MHz - HOLD/press your remote now...")
    try:
        time.sleep(seconds)
    except KeyboardInterrupt:
        pass
    finally:
        cb.cancel()
        lgpio.gpiochip_close(h)
        radio.idle()
        radio.close()
    return edges


def split_bursts(edges):
    """Split the edge stream into bursts on long quiet gaps."""
    bursts, cur = [], []
    for level, dur in edges:
        # A long LOW stretch is the gap between repeated frames.
        if level == 0 and dur >= BURST_GAP_US:
            if len(cur) >= MIN_BURST_PULSES:
                bursts.append(cur)
            cur = []
            continue
        if MIN_PULSE_US <= dur <= MAX_PULSE_US:
            cur.append([level, dur])
        else:
            # An out-of-range pulse (glitch/overlong) breaks the burst.
            if len(cur) >= MIN_BURST_PULSES:
                bursts.append(cur)
            cur = []
    if len(cur) >= MIN_BURST_PULSES:
        bursts.append(cur)
    return bursts


def signature(burst):
    """A coarse fingerprint so near-identical repeats group together:
    (pulse count, total duration rounded to ~5%)."""
    total = sum(p[1] for p in burst)
    return (len(burst), round(total / max(total, 1) and total, -2) // 100)


def cluster(bursts):
    """Group bursts by similar pulse count (+/-2) and similar length (+/-12%)."""
    groups = []
    for b in bursts:
        n, total = len(b), sum(p[1] for p in b)
        placed = False
        for g in groups:
            gn, gtot = g["n"], g["total"]
            if abs(n - gn) <= 2 and abs(total - gtot) <= 0.12 * gtot:
                g["members"].append(b)
                # keep running averages for stable matching
                g["n"] = (gn * (len(g["members"]) - 1) + n) // len(g["members"])
                g["total"] = (gtot * (len(g["members"]) - 1) + total) // len(g["members"])
                placed = True
                break
        if not placed:
            groups.append({"n": n, "total": total, "members": [b]})
    return groups


def scan(outfile, freq, seconds):
    edges = record_window(freq, seconds)
    if not edges:
        print("[!] No edges at all. Check GDO0 -> pin 22 wiring and the frequency.")
        sys.exit(1)

    bursts = split_bursts(edges)
    if not bursts:
        print(f"[!] Saw {len(edges)} edges but no structured bursts.")
        print("    Mostly noise. Try: hold the remote against the antenna, press")
        print("    repeatedly, and/or switch frequency (--freq 315).")
        sys.exit(1)

    groups = cluster(bursts)
    # The remote's frame repeats, so rank by how many near-identical copies we saw.
    groups.sort(key=lambda g: len(g["members"]), reverse=True)

    print(f"\n[+] {len(edges)} edges -> {len(bursts)} bursts -> {len(groups)} distinct shapes\n")
    print("    rank  repeats  pulses  ~length(ms)")
    for i, g in enumerate(groups[:6]):
        print(f"    {i:>4}  {len(g['members']):>7}  {g['n']:>6}  {g['total']/1000:>9.1f}")

    best = groups[0]
    if len(best["members"]) < 2:
        print("\n[!] Nothing repeated. The strongest sign of your remote is a shape")
        print("    that appears several times. Re-run and PRESS REPEATEDLY during")
        print("    the window so your frame repeats and rises to the top.")
        print("    (A single non-repeating burst is probably not your remote.)")
        sys.exit(1)

    # Save the longest member of the winning cluster (most complete capture).
    rep = max(best["members"], key=len)
    with open(outfile, "w") as fh:
        json.dump({"freq_mhz": freq, "pulses": rep}, fh)

    print(f"\n[+] Winner: rank 0 - repeated {len(best['members'])}x, {len(rep)} pulses.")
    print(f"    Saved to {outfile}. Replay it with:")
    print(f"      python3 subghz_capture_replay.py replay {outfile}")
    print("    If that's the wrong one, re-run and the repeated shape should win.")


def main():
    ap = argparse.ArgumentParser(description="Find your remote in a noisy band")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("scan")
    ps.add_argument("file")
    ps.add_argument("--freq", type=float, default=433.92)
    ps.add_argument("--seconds", type=float, default=6.0)
    args = ap.parse_args()
    if args.cmd == "scan":
        scan(args.file, args.freq, args.seconds)


if __name__ == "__main__":
    main()

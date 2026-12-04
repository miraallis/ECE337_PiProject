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

GPIO LIBRARY: pigpio (daemon must be running: `sudo pigpiod`).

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

import pigpio

from cc1101 import CC1101

GDO0 = 25  # BCM -> physical pin 22

MIN_PULSE_US = 80       # drop glitches shorter than this
MAX_PULSE_US = 20000    # anything longer is a gap between bursts, not a pulse
BURST_GAP_US = 8000     # a quiet stretch >= this ends a burst
MIN_BURST_PULSES = 16   # a real remote frame has many edges; ignore tiny bursts


def connect_pigpio():
    pi = pigpio.pi()
    if not pi.connected:
        print("[!] Can't reach the pigpio daemon. Start it with: sudo pigpiod")
        sys.exit(1)
    return pi


def record_window(freq, seconds):
    """Capture every edge for `seconds`, return a list of (level, dur_us)."""
    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)
    radio.receive_mode()

    pi = connect_pigpio()
    pi.set_mode(GDO0, pigpio.INPUT)

    edges = []
    state = {"last_tick": None, "last_level": None}

    def on_edge(gpio, level, tick):
        if level == pigpio.TIMEOUT:
            return
        if state["last_tick"] is not None:
            dur_us = pigpio.tickDiff(state["last_tick"], tick)
            edges.append((state["last_level"], dur_us))
        state["last_tick"] = tick
        state["last_level"] = level

    cb = pi.callback(GDO0, pigpio.EITHER_EDGE, on_edge)
    print(f"[*] Listening {seconds}s on {freq} MHz - HOLD/press your remote now...")
    try:
        time.sleep(seconds)
    except KeyboardInterrupt:
        pass
    finally:
        cb.cancel()
        radio.idle()
        radio.close()
        pi.stop()
    return edges


def split_bursts(edges):
    """Split the edge stream into bursts on long quiet gaps."""
    bursts, cur = [], []
    for level, dur in edges:
        if level == 0 and dur >= BURST_GAP_US:  # long LOW = gap between frames
            if len(cur) >= MIN_BURST_PULSES:
                bursts.append(cur)
            cur = []
            continue
        if MIN_PULSE_US <= dur <= MAX_PULSE_US:
            cur.append([level, dur])
        else:
            if len(cur) >= MIN_BURST_PULSES:
                bursts.append(cur)
            cur = []
    if len(cur) >= MIN_BURST_PULSES:
        bursts.append(cur)
    return bursts


def cluster(bursts):
    """Group bursts by similar pulse count (+/-2) and similar length (+/-12%)."""
    groups = []
    for b in bursts:
        n, total = len(b), sum(p[1] for p in b)
        placed = False
        for g in groups:
            if abs(n - g["n"]) <= 2 and abs(total - g["total"]) <= 0.12 * g["total"]:
                g["members"].append(b)
                m = len(g["members"])
                g["n"] = (g["n"] * (m - 1) + n) // m
                g["total"] = (g["total"] * (m - 1) + total) // m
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
        sys.exit(1)

    rep = max(best["members"], key=len)  # longest member = most complete capture
    with open(outfile, "w") as fh:
        json.dump({"freq_mhz": freq, "pulses": rep}, fh)

    print(f"\n[+] Winner: rank 0 - repeated {len(best['members'])}x, {len(rep)} pulses.")
    print(f"    Saved to {outfile}. Replay it with:")
    print(f"      python3 subghz_capture_replay.py replay {outfile}")


def main():
    ap = argparse.ArgumentParser(description="Find your remote in a noisy band (pigpio)")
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

#!/usr/bin/env python3
"""
rolling_check.py - decide whether a remote/fob is fixed-code or rolling-code.

Part of the ECE337 Pi signal multi-tool. Companion to subghz_capture_replay.py.

How it works: it captures several SEPARATE button presses, reduces each press to
a short/long symbol sequence (so capture jitter doesn't matter), and compares
them.

    - All presses give the SAME sequence  -> FIXED code  (replayable; vulnerable)
    - Each press gives a DIFFERENT sequence -> ROLLING code (replay won't work)

This needs only the fob - no receiver, nothing is transmitted. It's a read-only
measurement, squarely inside the project scope: capture only a fob a team member
owns.

Note on the method: within a single press a fob repeats the same frame several
times - that is NOT the test. The test is across separate presses. Press, let go,
press again, when the tool asks.

GPIO LIBRARY: pigpio (daemon must be running: `sudo pigpiod`).

Usage:
    python3 rolling_check.py [--freq 433.92] [--presses 3]
"""

import argparse
import sys
import time

import pigpio

from cc1101 import CC1101

GDO0 = 25
MIN_PULSE_US = 80
MAX_PULSE_US = 20000
BURST_GAP_US = 8000
MIN_BURST_PULSES = 16
MATCH_THRESHOLD = 0.90   # >= this fraction of symbols equal = "same code"


def connect_pigpio():
    pi = pigpio.pi()
    if not pi.connected:
        print("[!] Can't reach the pigpio daemon. Start it with: sudo pigpiod")
        sys.exit(1)
    return pi


def capture_one_press(pi, timeout_s=10):
    """Wait for one button press, return its cleanest frame as [[level,us],...]."""
    pulses = []
    state = {"last_tick": None, "last_level": None}

    def on_edge(gpio, level, tick):
        if level == pigpio.TIMEOUT:
            return
        if state["last_tick"] is not None:
            dur = pigpio.tickDiff(state["last_tick"], tick)
            if MIN_PULSE_US <= dur <= MAX_PULSE_US:
                pulses.append([state["last_level"], dur])
        state["last_tick"] = tick
        state["last_level"] = level

    cb = pi.callback(GDO0, pigpio.EITHER_EDGE, on_edge)
    start = time.time()
    last_count, idle = 0, 0
    while time.time() - start < timeout_s:
        time.sleep(0.1)
        if pulses and len(pulses) == last_count:
            idle += 1
            if idle >= 4 and len(pulses) >= MIN_BURST_PULSES:  # ~400ms quiet
                break
        else:
            idle = 0
        last_count = len(pulses)
    cb.cancel()
    return pulses


def symbolize(frame):
    """Reduce a frame to a short/long symbol string, robust to timing jitter.

    Threshold splits the HIGH-pulse durations into short vs long at the midpoint
    between their min and max, then each pulse becomes 'S' or 'L'.
    """
    highs = [d for lvl, d in frame if lvl == 1]
    if not highs:
        return ""
    threshold = (min(highs) + max(highs)) / 2
    return "".join("L" if d >= threshold else "S" for lvl, d in frame if lvl == 1)


def similarity(a, b):
    """Fraction of matching symbols over the overlapping length (0..1)."""
    if not a or not b:
        return 0.0
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    same = sum(1 for i in range(n) if a[i] == b[i])
    # Penalize large length differences (different frame structure).
    length_factor = n / max(len(a), len(b))
    return (same / n) * length_factor


def main():
    ap = argparse.ArgumentParser(description="Fixed vs rolling code check (pigpio)")
    ap.add_argument("--freq", type=float, default=433.92)
    ap.add_argument("--presses", type=int, default=3)
    args = ap.parse_args()

    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(args.freq)
    radio.receive_mode()

    pi = connect_pigpio()
    pi.set_mode(GDO0, pigpio.INPUT)

    print(f"[*] Fixed-vs-rolling check on {args.freq} MHz.")
    print(f"    I'll ask for {args.presses} SEPARATE presses. Press once, let go,")
    print("    wait for the prompt, press again. Hold the fob near the antenna.\n")

    symbols = []
    try:
        for i in range(args.presses):
            input(f"    Press ENTER, then press the fob once (press {i + 1}/{args.presses})... ")
            frame = capture_one_press(pi)
            sym = symbolize(frame)
            if len(sym) < MIN_BURST_PULSES:
                print(f"    [!] Weak/no capture ({len(sym)} symbols). Try again, fob closer.")
                # retry this press once
                frame = capture_one_press(pi)
                sym = symbolize(frame)
            symbols.append(sym)
            print(f"    captured {len(sym)} symbols.\n")
    finally:
        radio.idle()
        radio.close()
        pi.stop()

    good = [s for s in symbols if len(s) >= MIN_BURST_PULSES]
    if len(good) < 2:
        print("[!] Didn't get two clean presses. Move the fob closer to the antenna,")
        print("    confirm the frequency (--freq 315?), and re-run.")
        sys.exit(1)

    # Compare every press to the first.
    sims = [similarity(good[0], good[i]) for i in range(1, len(good))]
    avg = sum(sims) / len(sims)
    print("    press-to-press similarity:", ", ".join(f"{s:.0%}" for s in sims))

    if avg >= MATCH_THRESHOLD:
        print("\n[=] FIXED CODE: separate presses send the same code.")
        print("    -> Replayable. Your capture/replay demo will trigger the device.")
        print("    -> Defense to write up: rolling codes / challenge-response.")
    else:
        print("\n[=] ROLLING CODE: each press sends a different code.")
        print("    -> A captured press won't replay (the receiver moves on).")
        print("    -> This IS the defense working - a documentable result.")


if __name__ == "__main__":
    main()

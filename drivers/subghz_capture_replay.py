#!/usr/bin/env python3
"""
subghz_capture_replay.py - capture and replay OOK sub-GHz signals with the CC1101.

Part of the ECE337 Pi signal multi-tool. This is the garage-remote demo:
capture the raw on/off-keyed pulse train from a remote you own, then replay it.

    - Fixed-code remote  -> replay reproduces the same code -> receiver reacts.
    - Rolling-code remote -> replay sends a stale code       -> receiver ignores it.

That success/failure contrast IS the experiment. A replay that fails on a
rolling-code device is a correct result, not a bug: it demonstrates the defense.

ETHICS / SCOPE: capture and replay ONLY against devices a team member owns
(your own garage opener, your own test remote) in the contained lab. Do not
transmit on a neighbour's opener, a car, or any device you do not own - that is
outside the project waiver and can be illegal. Never attempt to defeat a
rolling-code system (jam-and-capture, relay, amplification are out of scope).

GPIO LIBRARY: this uses lgpio, the GPIO library that ships with Raspberry Pi OS
(Debian Trixie/Bookworm). The older pigpio is NOT available on Trixie - if a
tutorial tells you to install pigpio, ignore it; lgpio is the supported path.

HOW IT WORKS: in asynchronous serial mode the CC1101 is just the radio front end
(see cc1101.py). GDO0 (Pi GPIO25, pin 22) is the data line: during CAPTURE the Pi
reads it (the CC1101 mirrors the demodulated signal onto it), and during REPLAY
the Pi drives it (the CC1101 transmits whatever the Pi puts there).

Capture uses lgpio edge alerts with nanosecond timestamps - precise and reliable.
Replay drives the line in a tight busy-wait loop timed with perf_counter_ns().
Python replay timing has some jitter; for slow fixed-code remotes (~250-500 us
pulses) it is usually good enough. If a known-fixed-code replay is flaky, see the
note at the bottom of this file.

Setup on the Pi (Trixie):
    sudo apt install python3-lgpio    # usually already present
    pip3 install spidev
    # NO daemon to start - lgpio needs none.

Usage:
    python3 subghz_capture_replay.py capture code.json [--freq 433.92]
    python3 subghz_capture_replay.py replay  code.json [--freq 433.92] [--repeat 5]
"""

import argparse
import gc
import json
import sys
import time

import lgpio

from cc1101 import CC1101

GDO0 = 25  # BCM numbering -> physical pin 22

# Capture tuning. Pulses shorter than this (noise glitches) are dropped.
MIN_PULSE_US = 80
MAX_PULSES = 5000


def open_chip():
    """Open the Pi's GPIO chip. Pi 4 on Trixie is usually gpiochip0; some
    kernels expose the header as gpiochip4. Try 0, then 4."""
    for chip in (0, 4):
        try:
            return lgpio.gpiochip_open(chip), chip
        except lgpio.error:
            continue
    print("[!] Could not open a GPIO chip (tried gpiochip0 and gpiochip4).")
    sys.exit(1)


def capture(outfile, freq):
    """Record the OOK pulse train from a remote into a JSON file.

    Stores a list of [level, duration_us] pairs - the raw timing of the signal,
    which is all a fixed-code replay needs.
    """
    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)
    radio.receive_mode()

    h, _ = open_chip()
    lgpio.gpio_claim_alert(h, GDO0, lgpio.BOTH_EDGES)

    pulses = []
    state = {"last_ns": None, "last_level": None}

    def on_edge(chip, gpio, level, tick_ns):
        # level is 0 or 1 (2 = watchdog/timeout, ignore).
        if level > 1:
            return
        if state["last_ns"] is not None:
            dur_us = (tick_ns - state["last_ns"]) // 1000
            if dur_us >= MIN_PULSE_US and len(pulses) < MAX_PULSES:
                pulses.append([state["last_level"], dur_us])
        state["last_ns"] = tick_ns
        state["last_level"] = level

    cb = lgpio.callback(h, GDO0, lgpio.BOTH_EDGES, on_edge)

    print(f"[*] Listening on {freq} MHz. Press your remote once or twice...")
    print("    (Ctrl-C to stop early.)")
    try:
        last_count, idle_loops = 0, 0
        while len(pulses) < MAX_PULSES:
            time.sleep(0.2)
            if len(pulses) == last_count and last_count > 0:
                idle_loops += 1
                if idle_loops >= 3:  # ~600 ms with no new edges -> done
                    break
            else:
                idle_loops = 0
            last_count = len(pulses)
    except KeyboardInterrupt:
        pass
    finally:
        cb.cancel()
        lgpio.gpiochip_close(h)
        radio.idle()
        radio.close()

    if not pulses:
        print("[!] No signal captured. Check: remote battery, correct frequency")
        print("    (try --freq 315), and GDO0 wired to pin 22 (GPIO25).")
        sys.exit(1)

    with open(outfile, "w") as fh:
        json.dump({"freq_mhz": freq, "pulses": pulses}, fh)
    total_ms = sum(p[1] for p in pulses) / 1000.0
    print(f"[+] Captured {len(pulses)} pulses ({total_ms:.1f} ms) -> {outfile}")


def replay(infile, freq, repeat):
    """Replay a captured pulse train by driving GDO0 while the CC1101 transmits."""
    with open(infile) as fh:
        data = json.load(fh)
    pulses = data["pulses"]
    freq = freq or data.get("freq_mhz", 433.92)

    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)

    h, _ = open_chip()
    lgpio.gpio_claim_output(h, GDO0, 0)

    print(f"[*] Transmitting on {freq} MHz, {repeat}x...")
    radio.transmit_mode()

    # Busy-wait playback. Disable the garbage collector during a burst so a
    # collection pause doesn't stretch a pulse and corrupt the timing.
    gc.disable()
    try:
        for i in range(repeat):
            for level, dur_us in pulses:
                lgpio.gpio_write(h, GDO0, level)
                end = time.perf_counter_ns() + dur_us * 1000
                while time.perf_counter_ns() < end:
                    pass  # tight spin - most accurate timing Python can manage
            lgpio.gpio_write(h, GDO0, 0)
            time.sleep(0.25)  # inter-burst gap, like a real remote
            print(f"    sent {i + 1}/{repeat}")
    finally:
        gc.enable()
        lgpio.gpio_write(h, GDO0, 0)
        lgpio.gpiochip_close(h)
        radio.idle()
        radio.close()

    print("[+] Replay done.")
    print("    Fixed-code device: it should have reacted. Rolling-code device:")
    print("    nothing happens - that is the defense working. Record both.")


def main():
    ap = argparse.ArgumentParser(description="CC1101 OOK capture/replay (lgpio)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pc = sub.add_parser("capture")
    pc.add_argument("file")
    pc.add_argument("--freq", type=float, default=433.92)

    pr = sub.add_parser("replay")
    pr.add_argument("file")
    pr.add_argument("--freq", type=float, default=None)
    pr.add_argument("--repeat", type=int, default=5)

    args = ap.parse_args()
    if args.cmd == "capture":
        capture(args.file, args.freq)
    elif args.cmd == "replay":
        replay(args.file, args.freq, args.repeat)


if __name__ == "__main__":
    main()

# ---------------------------------------------------------------------------
# If a KNOWN fixed-code replay is unreliable (captures fine, but the device
# doesn't react on replay), it's almost always timing jitter in the busy-wait
# loop under OS scheduling. Options, in order of effort:
#   1. Run with higher priority:   sudo chrt -f 50 python3 subghz_capture_replay.py replay code.json
#   2. Pin to one core:            sudo taskset -c 3 python3 ... (keeps core 3 free for the spin loop)
#   3. Increase --repeat so at least one clean burst lands in the receiver window.
# These are worth trying before concluding a device is rolling-code.
# ---------------------------------------------------------------------------

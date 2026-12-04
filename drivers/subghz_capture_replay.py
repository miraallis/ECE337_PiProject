#!/usr/bin/env python3
"""
subghz_capture_replay.py - capture and replay OOK sub-GHz signals with the CC1101.

Part of the ECE337 Pi signal multi-tool. This is the garage-remote / fixed-code
demo: capture the raw on/off-keyed pulse train from a device you own, then
replay it.

    - Fixed-code device  (outlet remote, doorbell, old garage): replay reproduces
      the code -> the device reacts. The "it works" demo.
    - Rolling-code device (modern garage, car fob): replay sends a stale code ->
      the device ignores it. That failure IS the defense demonstration.

ETHICS / SCOPE: capture and replay ONLY against devices a team member owns, in
the contained lab. No transmitting on devices you don't own; no attempts to
defeat rolling-code / challenge-response systems (relay, amplification, jamming
are out of scope). The goal is to measure and document.

GPIO LIBRARY: this uses pigpio, whose DMA-timed waveforms give the most reliable
replay. The pigpio daemon must be running:
    sudo pigpiod                       # or: sudo systemctl start pigpiod
(If pigpio isn't installed on your OS, it can be built from source - see README.)

HOW IT WORKS: in asynchronous serial mode the CC1101 is just the radio front end
(see cc1101.py). GDO0 (Pi GPIO25, pin 22) is the data line: during CAPTURE the Pi
reads it (the CC1101 mirrors the demodulated signal onto it), and during REPLAY
the Pi drives it (the CC1101 transmits whatever the Pi puts there).

Setup on the Pi:
    sudo pigpiod
    pip3 install spidev

Usage:
    python3 subghz_capture_replay.py capture code.json [--freq 433.92]
    python3 subghz_capture_replay.py replay  code.json [--freq 433.92] [--repeat 5]
"""

import argparse
import json
import sys
import time

import pigpio

from cc1101 import CC1101

GDO0 = 25  # BCM numbering -> physical pin 22

MIN_PULSE_US = 80
END_IDLE_LOOPS = 3     # ~600 ms of no new edges = burst over
MAX_PULSES = 5000


def connect_pigpio():
    pi = pigpio.pi()
    if not pi.connected:
        print("[!] Can't reach the pigpio daemon. Start it with:")
        print("    sudo pigpiod")
        sys.exit(1)
    return pi


def capture(outfile, freq):
    """Record the OOK pulse train from a device into a JSON file.

    Stores a list of [level, duration_us] pairs - the raw timing of the signal,
    which is all a fixed-code replay needs.
    """
    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)
    radio.receive_mode()

    pi = connect_pigpio()
    pi.set_mode(GDO0, pigpio.INPUT)

    pulses = []
    state = {"last_tick": None, "last_level": None}

    def on_edge(gpio, level, tick):
        if level == pigpio.TIMEOUT:
            return
        if state["last_tick"] is not None:
            dur = pigpio.tickDiff(state["last_tick"], tick)  # microseconds
            if dur >= MIN_PULSE_US and len(pulses) < MAX_PULSES:
                pulses.append([state["last_level"], dur])
        state["last_tick"] = tick
        state["last_level"] = level

    cb = pi.callback(GDO0, pigpio.EITHER_EDGE, on_edge)

    print(f"[*] Listening on {freq} MHz. Press your remote once or twice...")
    print("    (Ctrl-C to stop early.)")
    try:
        last_count, idle_loops = 0, 0
        while len(pulses) < MAX_PULSES:
            time.sleep(0.2)
            if len(pulses) == last_count and last_count > 0:
                idle_loops += 1
                if idle_loops >= END_IDLE_LOOPS:
                    break
            else:
                idle_loops = 0
            last_count = len(pulses)
    except KeyboardInterrupt:
        pass
    finally:
        cb.cancel()
        radio.idle()
        radio.close()
        pi.stop()

    if not pulses:
        print("[!] No signal captured. Check: remote battery, correct frequency")
        print("    (try --freq 315), and GDO0 wired to pin 22 (GPIO25).")
        sys.exit(1)

    with open(outfile, "w") as fh:
        json.dump({"freq_mhz": freq, "pulses": pulses}, fh)
    total_ms = sum(p[1] for p in pulses) / 1000.0
    print(f"[+] Captured {len(pulses)} pulses ({total_ms:.1f} ms) -> {outfile}")


def replay(infile, freq, repeat):
    """Replay a captured pulse train by driving GDO0 while the CC1101 transmits.

    Uses a pigpio DMA waveform, so pulse timing is hardware-accurate.
    """
    with open(infile) as fh:
        data = json.load(fh)
    pulses = data["pulses"]
    freq = freq or data.get("freq_mhz", 433.92)

    radio = CC1101()
    radio.configure_ook()
    radio.set_frequency(freq)

    pi = connect_pigpio()
    pi.set_mode(GDO0, pigpio.OUTPUT)
    pi.write(GDO0, 0)

    # Build one DMA waveform from the captured pulse timings.
    pi.wave_clear()
    wf = []
    for level, dur in pulses:
        if level:
            wf.append(pigpio.pulse(1 << GDO0, 0, dur))   # GDO0 high for dur us
        else:
            wf.append(pigpio.pulse(0, 1 << GDO0, dur))   # GDO0 low for dur us
    pi.wave_add_generic(wf)
    wave_id = pi.wave_create()

    print(f"[*] Transmitting on {freq} MHz, {repeat}x...")
    radio.transmit_mode()
    try:
        for i in range(repeat):
            pi.wave_send_once(wave_id)
            while pi.wave_tx_busy():
                time.sleep(0.001)
            pi.write(GDO0, 0)
            time.sleep(0.25)  # inter-burst gap, like a real remote
            print(f"    sent {i + 1}/{repeat}")
    finally:
        pi.wave_delete(wave_id)
        radio.idle()
        radio.close()
        pi.stop()

    print("[+] Replay done.")
    print("    Fixed-code device: it should have reacted. Rolling-code device:")
    print("    nothing happens - that is the defense working. Record both.")


def main():
    ap = argparse.ArgumentParser(description="CC1101 OOK capture/replay (pigpio)")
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

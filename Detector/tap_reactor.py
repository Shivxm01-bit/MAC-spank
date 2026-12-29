#!/usr/bin/env python3
"""
spank_detector.py
-----------------
Listens to the built-in microphone and plays hit_sound.mp3 whenever a
sharp physical impact on the MacBook chassis is detected.

Detection pipeline
~~~~~~~~~~~~~~~~~~
  CALIBRATING  →  (1 s of silence)  →  LISTENING  →  (trigger)  →  COOLDOWN
                                            ↑                            |
                                            └────────────────────────────┘

  1. CALIBRATING  — first ~1 s of audio fills the baseline buffer with real
                    room-noise RMS values.  No trigger is possible.
  2. LISTENING    — each block is low-pass filtered (Butterworth, 150 Hz),
                    its RMS is compared to the rolling baseline, and a
                    sudden jump fires the trigger.
  3. COOLDOWN     — the callback drops ALL incoming blocks immediately
                    (return on first line) for COOLDOWN_SECONDS so the
                    speaker vibration cannot re-trigger the detector.

Requirements
~~~~~~~~~~~~
    pip install sounddevice numpy scipy

Usage
~~~~~
    python spank_detector.py

Place hit_sound.mp3 in the same directory as this script, or update SOUND_FILE.
"""

import os
import time
import threading
from collections import deque
from enum import Enum, auto

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi
import sounddevice as sd


# ============================================================================
# CONFIGURATION  — edit these to tune behaviour
# ============================================================================

SOUND_FILE        = "hit_sound.mp3"   # played on each confirmed detection

# Transient sensitivity (0.0 – 1.0).
#   Higher → more sensitive (softer taps trigger it).
#   Lower  → less sensitive (only hard hits trigger it).
SENSITIVITY       = 0.6

# Cooldown duration (seconds).  Must be ≥ length of hit_sound.mp3 plus a
# small buffer so the speaker vibration has fully decayed before the mic
# is re-armed.  2.0 s is deliberately generous.
COOLDOWN_SECONDS  = 2.0

# Low-pass filter cutoff.  150 Hz rejects all speech and HF ambient noise
# while passing chassis-impact energy (typically < 80 Hz).
# Try 100 Hz if voice still leaks on your specific mic model.
LOWPASS_CUTOFF_HZ = 150

# Butterworth filter order.  4 → −80 dB/decade roll-off; kills speech cleanly.
FILTER_ORDER      = 4

# Calibration: collect this many seconds of quiet room audio at startup.
CALIBRATION_SECS  = 1.0

# Rolling baseline window (blocks).  Used during LISTENING phase.
# 40 blocks × 512 frames @ 44 100 Hz ≈ 465 ms of history.
BASELINE_WINDOW   = 40

# Transient ratio bounds.  The current block's RMS must exceed the baseline
# mean by TRANSIENT_RATIO before a trigger fires.
# SENSITIVITY=1.0 → ratio=MIN (fires easily); SENSITIVITY=0.0 → ratio=MAX.
_RATIO_MIN        = 2.5
_RATIO_MAX        = 8.0

# Audio hardware settings
SAMPLE_RATE       = 44100
BLOCK_SIZE        = 512     # ~11.6 ms per callback
CHANNELS          = 1

# ============================================================================
# DERIVED CONSTANTS
# ============================================================================

TRANSIENT_RATIO      = _RATIO_MAX - SENSITIVITY * (_RATIO_MAX - _RATIO_MIN)
CALIBRATION_BLOCKS   = int(np.ceil(CALIBRATION_SECS * SAMPLE_RATE / BLOCK_SIZE))

# ============================================================================
# DETECTOR STATE  (a simple three-state machine)
# ============================================================================

class _State(Enum):
    CALIBRATING = auto()   # collecting baseline; no triggers possible
    LISTENING   = auto()   # normal detection active
    COOLDOWN    = auto()   # dropping all audio; waiting for speaker to decay

_state      = _State.CALIBRATING
_state_lock = threading.Lock()

# ============================================================================
# BUTTERWORTH LOW-PASS FILTER  (built once, never rebuilt)
# ============================================================================

# SOS (second-order-sections) form is numerically stable at high orders.
_sos = butter(
    N      = FILTER_ORDER,
    Wn     = LOWPASS_CUTOFF_HZ,
    btype  = "low",
    fs     = SAMPLE_RATE,
    output = "sos",
)

# Per-block filter state — preserves phase continuity across callbacks.
# Access is serialised by _zi_lock because the audio callback and the
# calibration routine both touch it.
_sos_zi   = sosfilt_zi(_sos) * 0.0   # zero initial conditions
_zi_lock  = threading.Lock()


def _apply_lowpass(block: np.ndarray) -> np.ndarray:
    """Filter one mono block; update persistent state for next block."""
    global _sos_zi
    with _zi_lock:
        filtered, _sos_zi = sosfilt(_sos, block, zi=_sos_zi)
    return filtered.astype(np.float32)

# ============================================================================
# ROLLING BASELINE  (used only in LISTENING state)
# ============================================================================

# Pre-filled with a tiny epsilon so division never hits zero before the
# first real values arrive from calibration.
_baseline: deque = deque(maxlen=BASELINE_WINDOW)
_baseline.extend([1e-6] * BASELINE_WINDOW)

# ============================================================================
# CALIBRATION ACCUMULATOR  (used only in CALIBRATING state)
# ============================================================================

_cal_blocks:    list  = []    # RMS of each calibration block
_cal_lock = threading.Lock()

# ============================================================================
# PLAYBACK
# ============================================================================

def _play_sound() -> None:
    """Spawn afplay in the background; returns in microseconds."""
    if not os.path.isfile(SOUND_FILE):
        print(f"  [!] '{SOUND_FILE}' not found — skipping playback.")
        return
    os.system(f'afplay "{SOUND_FILE}" &')

# ============================================================================
# TRIGGER  (called only from LISTENING state, inside a lock check)
# ============================================================================

def _fire_trigger(rms: float, baseline_mean: float) -> None:
    """
    Transition LISTENING → COOLDOWN, play the sound, then return to LISTENING
    after COOLDOWN_SECONDS.  All work after the state flip runs on a daemon
    thread so the audio callback is not delayed.
    """
    global _state

    ratio = rms / baseline_mean if baseline_mean > 0 else 0.0
    print(f"  [✓] Impact!  rms={rms:.5f}  baseline={baseline_mean:.5f}"
          f"  ratio={ratio:.1f}×  → cooldown {COOLDOWN_SECONDS:.1f} s")

    def _play_then_rearm() -> None:
        global _state
        _play_sound()
        time.sleep(COOLDOWN_SECONDS)
        with _state_lock:
            _state = _State.LISTENING
        print("  [·] Cooldown over — listening resumed.")

    threading.Thread(target=_play_then_rearm, daemon=True).start()

# ============================================================================
# AUDIO CALLBACK  (sounddevice high-priority thread, ~86 calls/sec)
# ============================================================================

def audio_callback(
    indata:    np.ndarray,        # (BLOCK_SIZE, CHANNELS), float32
    frames:    int,
    time_info,                    # sounddevice CData — not used
    status:    sd.CallbackFlags,
) -> None:
    global _state

    # ── Gate 1: log hardware issues but never crash ──────────────────────
    if status:
        print(f"  [!] sounddevice: {status}")

    # ── Gate 2: COOLDOWN — hard drop, no processing whatsoever ──────────
    # This is the critical fix: we read _state under the lock and return
    # immediately so zero CPU is spent and no transient can accumulate.
    with _state_lock:
        current_state = _state

    if current_state is _State.COOLDOWN:
        return   # ← unconditional early exit; nothing else runs

    # ── Filter first, measure second ────────────────────────────────────
    mono     = indata[:, 0]
    filtered = _apply_lowpass(mono)
    rms      = float(np.sqrt(np.mean(filtered ** 2)))

    # ── CALIBRATING: accumulate blocks, transition when window is full ───
    if current_state is _State.CALIBRATING:
        with _cal_lock:
            _cal_blocks.append(rms)
            collected = len(_cal_blocks)

        if collected >= CALIBRATION_BLOCKS:
            # Seed the rolling baseline with the measured room-noise RMS.
            with _cal_lock:
                cal_mean = float(np.mean(_cal_blocks))

            _baseline.clear()
            _baseline.extend([cal_mean] * BASELINE_WINDOW)

            with _state_lock:
                _state = _State.LISTENING

            print(f"  [✓] Calibration complete — room noise RMS: {cal_mean:.6f}")
            print(f"      Trigger threshold: baseline × {TRANSIENT_RATIO:.1f}  "
                  f"≈  {cal_mean * TRANSIENT_RATIO:.6f}")
            print(f"\n  Listening… press Ctrl+C to stop.\n")
        return   # never trigger during calibration

    # ── LISTENING: transient detection ───────────────────────────────────
    baseline_mean = float(np.mean(_baseline))

    if rms > baseline_mean * TRANSIENT_RATIO:
        # Transition state immediately (under lock) before spawning the
        # playback thread so no second callback can also see LISTENING.
        with _state_lock:
            if _state is _State.LISTENING:          # re-check inside lock
                _state = _State.COOLDOWN
            else:
                return                              # another thread beat us

        _fire_trigger(rms, baseline_mean)
        # Do NOT append the spike to the baseline — it would inflate the
        # rolling mean and temporarily blind the detector.
    else:
        _baseline.append(rms)

# ============================================================================
# ENTRY POINT
# ============================================================================

def main() -> None:
    print()
    print("=" * 60)
    print("  spank_detector  —  chassis impact detection")
    print("=" * 60)
    print(f"  Sensitivity      : {SENSITIVITY:.2f}  →  ratio ×{TRANSIENT_RATIO:.1f}")
    print(f"  LPF cutoff       : {LOWPASS_CUTOFF_HZ} Hz  "
          f"(Butterworth order {FILTER_ORDER})")
    print(f"  Calibration      : {CALIBRATION_SECS:.1f} s  "
          f"({CALIBRATION_BLOCKS} blocks of silence)")
    print(f"  Cooldown         : {COOLDOWN_SECONDS:.1f} s  "
          f"(mic fully muted during playback)")
    print(f"  Baseline window  : {BASELINE_WINDOW} blocks  "
          f"(~{BASELINE_WINDOW * BLOCK_SIZE / SAMPLE_RATE * 1000:.0f} ms)")
    print(f"  Sound file       : {SOUND_FILE}")
    print()

    if not os.path.isfile(SOUND_FILE):
        print(f"  WARNING: '{SOUND_FILE}' not found in the current directory.")
        print(f"  Detection will run but playback will silently fail.\n")

    print(f"  Calibrating for {CALIBRATION_SECS:.0f} s — stay quiet…\n")

    with sd.InputStream(
        samplerate = SAMPLE_RATE,
        blocksize  = BLOCK_SIZE,
        channels   = CHANNELS,
        dtype      = "float32",
        callback   = audio_callback,
    ):
        try:
            while True:
                time.sleep(0.1)
        except KeyboardInterrupt:
            print("\n  Stopped.")


if __name__ == "__main__":
    main()
"""Spot fake quality: FLACs made from MP3s, "320s" re-encoded from 128s.

Lossy encoders cut the top end off with a steep low-pass: about 16 kHz for 128k,
19-20 kHz for 320k. A genuine lossless file keeps going to 21-22 kHz. We decode a
stretch from the middle of the track, average its spectrum, and find the highest
frequency that still carries real energy.

Some genuine masters are rolled off (old disco, vinyl rips), so this only flags;
nothing is ever deleted because of it.
"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("quality")

RATE = 44100
LOSSLESS = {"flac", "wav", "aiff", "aif", "alac"}
LOSSLESS_MIN_KHZ = 19.5   # below this a "lossless" file was almost certainly lossy first
MP3_320_MIN_KHZ = 18.5    # below this a "320" is really a 192 or 128
LOSSY_MIN_KHZ = 17.5      # below this a 192+ file was made from a 128 (real 192s reach about 18.5)
CLIFF_DB = 20             # a lossy encoder's low-pass drops at least this much within ~1 kHz


@dataclass
class Verdict:
    status: str            # "ok", "suspect" or "unknown"
    cutoff_khz: float | None
    note: str


def _decode(path: Path, start: float = 30, seconds: float = 60, ffmpeg: str = "ffmpeg"):
    import numpy as np
    cmd = [ffmpeg, "-v", "error", "-ss", str(start), "-t", str(seconds), "-i", str(path),
           "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"]
    out = subprocess.run(cmd, capture_output=True, timeout=120).stdout
    data = np.frombuffer(out, dtype=np.float32)
    if data.size < RATE * 5 and start:
        return _decode(path, 0, seconds, ffmpeg)  # short file: take it from the top
    return data


def cutoff_khz(path: Path, ffmpeg: str = "ffmpeg") -> float | None:
    """Highest frequency (kHz) with real energy, or None if the audio is too short/quiet."""
    import numpy as np
    x = _decode(path, ffmpeg=ffmpeg)
    n = 8192
    if x.size < n * 8 or float(np.sqrt(np.mean(x ** 2))) < 1e-4:
        return None
    frames = x[: (x.size // n) * n].reshape(-1, n) * np.hanning(n)
    power = np.mean(np.abs(np.fft.rfft(frames, axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(n, 1 / RATE)
    # 100 Hz bands, in dB
    edges = np.arange(0, RATE / 2, 100.0)
    idx = np.digitize(freqs, edges) - 1
    bands = np.array([power[idx == i].mean() if np.any(idx == i) else 0 for i in range(len(edges))])
    db = 10 * np.log10(bands + 1e-20)
    if np.median(db[(edges >= 1000) & (edges < 10000)]) < -100:
        return None
    # Look for the encoder's brick wall: a cliff of CLIFF_DB within ~1 kHz, between
    # 14 and 21.5 kHz. Natural roll-off in real masters is far more gradual.
    best_f, best_step = None, 0.0
    for i in range(len(edges)):
        f = edges[i]
        if f < 14000 or f > 21500:
            continue
        below = db[max(0, i - 8):i].mean()
        above = db[i + 2:i + 12]
        if above.size < 5:
            continue
        step = below - above.mean()
        if step > best_step:
            best_f, best_step = f, step
    if best_f is not None and best_step >= CLIFF_DB:
        return round(float(best_f) / 1000, 1)
    return round(RATE / 2000, 1)  # no wall: content runs to the top


def is_lossy_label(fmt: str | None) -> bool:
    """A plain below-320 label from Soulseek ("AAC 256", "MP3 192"). SoundCloud and YouTube
    ones ("AAC 160 (SC stream)") don't count; they're already flagged as low quality."""
    return fmt != "MP3 320" and bool(re.fullmatch(r"[A-Z0-9]+ \d+", fmt or ""))


def judge(path: Path, fmt: str | None, ffmpeg: str = "ffmpeg") -> Verdict:
    """fmt is the label we downloaded it as ("FLAC", "MP3 320", ...)."""
    ext = path.suffix.lower().lstrip(".")
    claims_lossless = ext in LOSSLESS or fmt == "ALAC"
    claims_320 = ext == "mp3" and "320" in (fmt or "")
    claims_lossy = not claims_320 and is_lossy_label(fmt)
    if not (claims_lossless or claims_320 or claims_lossy):
        return Verdict("unknown", None, "")
    try:
        khz = cutoff_khz(path, ffmpeg)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.info("Couldn't analyse %s: %s", path, e)
        return Verdict("unknown", None, "")
    if khz is None:
        return Verdict("unknown", None, "")
    if claims_lossless and khz < LOSSLESS_MIN_KHZ:
        return Verdict("suspect", khz, f"Suspect: {'ALAC' if ext == 'm4a' else ext.upper()} cuts off at {khz} kHz, likely made from an MP3")
    if claims_320 and khz < MP3_320_MIN_KHZ:
        return Verdict("suspect", khz, f"Suspect: 320 cuts off at {khz} kHz, likely re-encoded from a lower bitrate")
    if claims_lossy and khz < LOSSY_MIN_KHZ:
        return Verdict("suspect", khz, f"Suspect: {fmt} cuts off at {khz} kHz, likely re-encoded from a lower bitrate")
    return Verdict("ok", khz, f"Checked: {khz} kHz")

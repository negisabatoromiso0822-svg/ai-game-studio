"""Procedural sound synthesis (no external API needed).

The sound-designer AI outputs JSON parameters; this module renders them to WAV.

SFX spec:  {"name": "jump", "wave": "square|sine|saw|triangle|noise", "freq_start": 300,
            "freq_end": 900, "duration": 0.2, "volume": 0.5, "attack": 0.01, "release": 0.1,
            "layers": [ ...same keys, mixed on top... ]}
BGM spec:  {"name": "bgm_main", "bpm": 120, "loops": 2,
            "tracks": [{"wave": "square", "volume": 0.25, "notes": ["C4:1", "E4:0.5", "R:0.5", ...]}]}
"""
from __future__ import annotations

import io
import math
import random
import re
import wave

SR = 22050
NOTE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _osc(kind: str, phase: float) -> float:
    p = phase % 1.0
    if kind == "square":
        return 1.0 if p < 0.5 else -1.0
    if kind == "saw":
        return 2 * p - 1
    if kind == "triangle":
        return 4 * abs(p - 0.5) - 1
    if kind == "noise":
        return random.uniform(-1, 1)
    return math.sin(2 * math.pi * p)


def _tone(kind="square", f0=440.0, f1=None, dur=0.2, vol=0.5, attack=0.01, release=0.05) -> list[float]:
    f1 = f0 if f1 is None else f1
    n = max(1, int(float(dur) * SR))
    a, r = max(1, attack * SR), max(1, release * SR)
    out, phase = [], 0.0
    for i in range(n):
        t = i / n
        phase += (f0 + (f1 - f0) * t) / SR
        env = min(1.0, i / a) * min(1.0, (n - i) / r)
        out.append(_osc(kind, phase) * env * vol)
    return out


def _mix(tracks: list[list[float]]) -> list[float]:
    n = max((len(t) for t in tracks), default=0)
    out = [0.0] * n
    for t in tracks:
        for i, s in enumerate(t):
            out[i] += s
    return [max(-1.0, min(1.0, s)) for s in out]


def _to_wav(samples: list[float]) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(b"".join(int(s * 32767).to_bytes(2, "little", signed=True) for s in samples))
    return buf.getvalue()


def _f(spec: dict, key: str, default: float) -> float:
    try:
        return float(spec.get(key, default))
    except (TypeError, ValueError):
        return default


def synth_sfx(spec: dict) -> bytes:
    def one(s):
        return _tone(
            s.get("wave", "square"),
            _f(s, "freq_start", 440),
            _f(s, "freq_end", _f(s, "freq_start", 440)),
            min(_f(s, "duration", 0.2), 5.0),
            _f(s, "volume", 0.5),
            _f(s, "attack", 0.01),
            _f(s, "release", 0.08),
        )
    return _to_wav(_mix([one(spec)] + [one(layer) for layer in spec.get("layers", [])[:4]]))


def _note_freq(name: str) -> float | None:
    m = re.match(r"^([A-Ga-g])([#b]?)(-?\d)$", name.strip())
    if not m:
        return None
    semi = NOTE[m.group(1).upper()] + (1 if m.group(2) == "#" else -1 if m.group(2) == "b" else 0)
    midi = 12 * (int(m.group(3)) + 1) + semi
    return 440.0 * 2 ** ((midi - 69) / 12)


def synth_bgm(spec: dict) -> bytes:
    beat = 60.0 / max(40.0, min(240.0, _f(spec, "bpm", 120)))
    loops = int(max(1, min(8, _f(spec, "loops", 2))))
    rendered = []
    for tr in spec.get("tracks", [])[:4]:
        kind, vol = tr.get("wave", "square"), _f(tr, "volume", 0.2)
        seq: list[float] = []
        for tok in tr.get("notes", [])[:512]:
            name, _, beats = str(tok).partition(":")
            try:
                d = float(beats or 1) * beat
            except ValueError:
                d = beat
            f = _note_freq(name)
            seq += _tone(kind, f, f, d, vol, 0.01, min(0.05, d / 3)) if f else [0.0] * int(d * SR)
        rendered.append(seq * loops)
    return _to_wav(_mix(rendered) if rendered else [0.0] * SR)

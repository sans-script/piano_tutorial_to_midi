"""MIDI post-processing: octave transposition, fractional beat-grid alignment, and rhythmic quantization."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import mido
import numpy as np


# Krumhansl-Schmuckler major and minor key profiles (C..B).
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])

# Circle-of-fifths key mapping: fifths (-7..+7) -> major tonic pitch class (0..11).
_FIFTHS_TO_MAJOR_PC = {f: (f * 7) % 12 for f in range(-7, 8)}


@dataclass(frozen=True)
class NoteEvent:
    """Single note event in real seconds."""

    start_sec: float
    end_sec: float
    pitch: int
    velocity: int
    hand: str  # "right" or "left"

    @property
    def duration_sec(self) -> float:
        return max(0.0, self.end_sec - self.start_sec)


@dataclass(frozen=True)
class QuantizedEvent:
    """Quantized note or chord event in quarter-note beats."""

    onset_beats: float
    duration_beats: float
    pitches: tuple[int, ...]
    velocity: int
    hand: str  # "right" or "left"


def _infer_hand(track_index: int, track_name: str, pitch: int) -> str:
    lowered = (track_name or "").lower()
    if "left" in lowered:
        return "left"
    if "right" in lowered:
        return "right"
    if track_index == 2:
        return "left"
    if track_index == 1:
        return "right"
    return "left" if pitch < 60 else "right"


def extract_note_events(midi_path: str | Path) -> tuple[list[NoteEvent], float, tuple[int, int]]:
    """Read a MIDI file and return note events in seconds, initial BPM, and time signature."""
    mid = mido.MidiFile(str(midi_path))
    ticks_per_beat = mid.ticks_per_beat or 480

    # Build global tempo map across all tracks (tick -> tempo_us).
    tempo_changes: list[tuple[int, int]] = [(0, 500_000)]
    time_signature = (4, 4)
    for track in mid.tracks:
        abs_tick = 0
        for msg in track:
            abs_tick += msg.time
            if msg.type == "set_tempo":
                tempo_changes.append((abs_tick, msg.tempo))
            elif msg.type == "time_signature" and time_signature == (4, 4):
                time_signature = (msg.numerator, msg.denominator)

    # Deduplicate tempo changes at identical ticks, keeping the latest message.
    dedup_tempo: dict[int, int] = {}
    for tick, us in tempo_changes:
        dedup_tempo[tick] = us
    sorted_tempos = sorted(dedup_tempo.items())

    # Precompute cumulative seconds at each tempo segment boundary.
    tempo_segments: list[tuple[int, float, int]] = []  # (start_tick, start_sec, tempo_us)
    cur_sec = 0.0
    prev_tick, prev_tempo = sorted_tempos[0]
    tempo_segments.append((prev_tick, 0.0, prev_tempo))
    for tick, us in sorted_tempos[1:]:
        cur_sec += mido.tick2second(tick - prev_tick, ticks_per_beat, prev_tempo)
        tempo_segments.append((tick, cur_sec, us))
        prev_tick, prev_tempo = tick, us

    def tick_to_sec(target_tick: int) -> float:
        seg_tick, seg_sec, seg_tempo = tempo_segments[0]
        for st_tick, st_sec, st_tempo in tempo_segments:
            if st_tick <= target_tick:
                seg_tick, seg_sec, seg_tempo = st_tick, st_sec, st_tempo
            else:
                break
        return seg_sec + mido.tick2second(target_tick - seg_tick, ticks_per_beat, seg_tempo)

    events: list[NoteEvent] = []
    for tidx, track in enumerate(mid.tracks):
        abs_tick = 0
        active: dict[tuple[int, int], tuple[float, int]] = {}
        for msg in track:
            abs_tick += msg.time
            sec = tick_to_sec(abs_tick)
            channel = getattr(msg, "channel", 0)
            if msg.type == "note_on" and msg.velocity > 0:
                key = (channel, msg.note)
                if key in active:
                    prev_start, prev_vel = active.pop(key)
                    if sec > prev_start:
                        events.append(
                            NoteEvent(
                                start_sec=prev_start,
                                end_sec=sec,
                                pitch=msg.note,
                                velocity=prev_vel,
                                hand=_infer_hand(tidx, track.name, msg.note),
                            )
                        )
                active[key] = (sec, msg.velocity)
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                key = (channel, msg.note)
                if key in active:
                    start_sec, vel = active.pop(key)
                    if sec > start_sec:
                        events.append(
                            NoteEvent(
                                start_sec=start_sec,
                                end_sec=sec,
                                pitch=msg.note,
                                velocity=vel,
                                hand=_infer_hand(tidx, track.name, msg.note),
                            )
                        )

    events.sort(key=lambda e: (e.start_sec, e.hand, e.pitch))
    initial_bpm = float(mido.tempo2bpm(sorted_tempos[0][1]))
    return events, initial_bpm, time_signature


def transpose_events(events: Iterable[NoteEvent], semitones: int) -> list[NoteEvent]:
    """Shift all event pitches by `semitones` (clamped to valid MIDI 0..127)."""
    if semitones == 0:
        return list(events)
    shifted: list[NoteEvent] = []
    for ev in events:
        new_pitch = ev.pitch + semitones
        if not 0 <= new_pitch <= 127:
            raise ValueError(f"Transposed pitch {new_pitch} is outside MIDI range 0..127.")
        shifted.append(
            NoteEvent(
                start_sec=ev.start_sec,
                end_sec=ev.end_sec,
                pitch=new_pitch,
                velocity=ev.velocity,
                hand=ev.hand,
            )
        )
    return shifted


def fit_beat_grid(
    events: list[NoteEvent],
    fallback_bpm: float = 120.0,
    chord_cluster_sec: float = 0.25,
) -> tuple[float, float]:
    """Fit a drift-free fractional BPM and downbeat anchor `t0` (in seconds).

    Tutorial videos at 60 fps often run at a fractional pulse (e.g. 77.5 or 155.0 BPM)
    while integer BPM estimators round to the nearest integer (e.g. 78 BPM), causing
    progressive beat drift over several minutes. Regressing left-hand chord onsets
    against an integer step grid recovers both the exact period and the true `t0`.
    """
    if not events:
        return fallback_bpm, 0.0

    first_note_sec = min(e.start_sec for e in events)
    lh_events = [e for e in events if e.hand == "left"]
    anchor_source = lh_events if len(lh_events) >= 6 else events

    # Group near-simultaneous chord notes into single chord onset timestamps.
    cluster_starts: list[float] = []
    for ev in sorted(anchor_source, key=lambda e: e.start_sec):
        if not cluster_starts or ev.start_sec - cluster_starts[-1] > chord_cluster_sec:
            cluster_starts.append(ev.start_sec)

    if len(cluster_starts) < 4:
        return fallback_bpm, first_note_sec

    diffs = np.diff(cluster_starts)
    positive_diffs = diffs[diffs > chord_cluster_sec]
    if len(positive_diffs) == 0:
        return fallback_bpm, first_note_sec

    period_est = float(np.median(positive_diffs))
    steps = np.round((np.array(cluster_starts) - cluster_starts[0]) / period_est)
    if len(np.unique(steps)) < 3:
        return fallback_bpm, first_note_sec

    # Robust two-pass linear fit (ignore outliers > 15% of period_est).
    slope, intercept = np.polyfit(steps, cluster_starts, 1)
    residuals = np.abs(np.array(cluster_starts) - (intercept + slope * steps))
    inliers = residuals <= max(0.08, 0.15 * period_est)
    if inliers.sum() >= 3:
        slope, intercept = np.polyfit(steps[inliers], np.array(cluster_starts)[inliers], 1)

    if slope <= 0:
        return fallback_bpm, first_note_sec

    # Map chord period to beats: support 1, 2, 3 (e.g. 3/4 waltz), or 4 beats per chord.
    candidates = []
    for beats_per_chord in (1.0, 2.0, 3.0, 4.0):
        cand_bpm = 60.0 * beats_per_chord / float(slope)
        if 40.0 <= cand_bpm <= 220.0:
            candidates.append((abs(cand_bpm - fallback_bpm), cand_bpm))
    if not candidates:
        return fallback_bpm, float(intercept)

    _, fitted_bpm = min(candidates)
    t0 = float(min(intercept, first_note_sec)) if abs(intercept - first_note_sec) < 0.25 else float(first_note_sec)
    return round(fitted_bpm, 3), t0


def estimate_key_fifths(events: Iterable[NoteEvent]) -> int:
    """Estimate the closest key signature as circle-of-fifths (-7..+7)."""
    weights = np.zeros(12, dtype=float)
    for ev in events:
        weights[ev.pitch % 12] += max(0.05, ev.duration_sec)
    if weights.sum() == 0:
        return 0

    best_fifths = 0
    best_corr = -float("inf")
    for fifths, major_pc in _FIFTHS_TO_MAJOR_PC.items():
        minor_pc = (major_pc + 9) % 12
        maj_rotated = np.roll(_MAJOR_PROFILE, major_pc)
        min_rotated = np.roll(_MINOR_PROFILE, minor_pc)
        maj_corr = float(np.corrcoef(weights, maj_rotated)[0, 1])
        min_corr = float(np.corrcoef(weights, min_rotated)[0, 1])
        score = max(maj_corr, min_corr)
        if score > best_corr:
            best_corr = score
            best_fifths = fifths
    return best_fifths


def quantize_events(
    events: list[NoteEvent],
    grid_bpm: float,
    t0: float = 0.0,
    grid_step_beats: float = 0.25,
    close_lh_gaps_beats: float = 0.5,
    close_rh_blink_beats: float = 0.25,
) -> list[QuantizedEvent]:
    """Quantize real-time note events onto a clean rhythmic beat grid.

    - Converts seconds to beats relative to `t0` using `grid_bpm` (which may be
      fractional, e.g. 77.5 BPM, to avoid long-term drift).
    - Snaps onsets and durations to `grid_step_beats` (e.g. 0.25 = 16th note),
      eliminating Synthesia frame-level jitter that turns into 32nd/64th rests
      and spurious tuplets in MuseScore.
    - Closes short key-blink gaps (`<= close_rh_blink_beats` on melody,
      `<= close_lh_gaps_beats` on accompaniment chords) while keeping genuine rests.
    """
    if not events or grid_bpm <= 0 or grid_step_beats <= 0:
        return []

    quantized: list[QuantizedEvent] = []
    for hand in ("right", "left"):
        hand_events = [e for e in events if e.hand == hand]
        if not hand_events:
            continue

        by_onset: dict[float, list[tuple[float, int, int]]] = {}
        for ev in hand_events:
            b0 = max(0.0, (ev.start_sec - t0) * grid_bpm / 60.0)
            b1 = max(b0 + grid_step_beats, (ev.end_sec - t0) * grid_bpm / 60.0)
            q0 = round(b0 / grid_step_beats) * grid_step_beats
            q_dur = max(grid_step_beats, round((b1 - b0) / grid_step_beats) * grid_step_beats)
            # Round to 6 decimals to avoid IEEE-754 key fragmentation when grid_step_beats is 1/3 etc.
            q0 = round(q0, 6)
            q_dur = round(q_dur, 6)
            by_onset.setdefault(q0, []).append((q_dur, ev.pitch, ev.velocity))

        onsets = sorted(by_onset.keys())
        gap_limit = close_lh_gaps_beats if hand == "left" else close_rh_blink_beats
        for idx, q0 in enumerate(onsets):
            items = by_onset[q0]
            pitches = tuple(sorted({p for _, p, _ in items}))
            vel = max(v for _, _, v in items)
            dur = max(d for d, _, _ in items)
            if idx + 1 < len(onsets):
                next_q0 = onsets[idx + 1]
                gap = next_q0 - (q0 + dur)
                if 0.0 < gap <= gap_limit:
                    dur = round(next_q0 - q0, 6)
                elif q0 + dur > next_q0:
                    dur = max(grid_step_beats, round(next_q0 - q0, 6))
            quantized.append(
                QuantizedEvent(
                    onset_beats=q0,
                    duration_beats=dur,
                    pitches=pitches,
                    velocity=vel,
                    hand=hand,
                )
            )

    quantized.sort(key=lambda e: (e.onset_beats, e.hand))
    return quantized


def export_quantized_midi(
    quantized: list[QuantizedEvent],
    output_path: str | Path,
    bpm: float,
    time_signature: tuple[int, int] = (4, 4),
    ticks_per_beat: int = 480,
) -> Path:
    """Write quantized events to a clean Type-1 MIDI file with separate hand tracks."""
    out = Path(output_path)
    mid = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)
    tempo_us = mido.bpm2tempo(bpm)

    conductor = mido.MidiTrack()
    conductor.append(mido.MetaMessage("set_tempo", tempo=tempo_us, time=0))
    conductor.append(
        mido.MetaMessage(
            "time_signature",
            numerator=time_signature[0],
            denominator=time_signature[1],
            time=0,
        )
    )
    conductor.append(mido.MetaMessage("end_of_track", time=0))
    mid.tracks.append(conductor)

    for hand, track_name, channel in (("right", "Right hand", 0), ("left", "Left hand", 1)):
        track = mido.MidiTrack()
        track.append(mido.MetaMessage("track_name", name=track_name, time=0))

        raw_msgs: list[tuple[int, int, str, int, int]] = []  # (tick, priority, type, pitch, vel)
        for ev in quantized:
            if ev.hand != hand:
                continue
            on_tick = round(ev.onset_beats * ticks_per_beat)
            off_tick = max(on_tick + 1, round((ev.onset_beats + ev.duration_beats) * ticks_per_beat))
            for pitch in ev.pitches:
                raw_msgs.append((on_tick, 1, "note_on", pitch, ev.velocity))
                raw_msgs.append((off_tick, 0, "note_off", pitch, 0))

        raw_msgs.sort(key=lambda item: (item[0], item[1], item[3]))
        prev_tick = 0
        for tick, _, msg_type, pitch, vel in raw_msgs:
            delta = max(0, tick - prev_tick)
            track.append(mido.Message(msg_type, channel=channel, note=pitch, velocity=vel, time=delta))
            prev_tick = tick
        track.append(mido.MetaMessage("end_of_track", time=0))
        mid.tracks.append(track)

    mid.save(str(out))
    return out

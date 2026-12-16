"""Pure-Python MusicXML 4.0 exporter for quantized two-hand piano scores."""

from __future__ import annotations

from fractions import Fraction
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from midi_to_score.quantizer import QuantizedEvent


# Divisible by 2, 3, 4, 8, 16, 32 -> exact integer MusicXML durations.
DIVISIONS = 96

_SHARP_ORDER = ("F", "C", "G", "D", "A", "E", "B")
_FLAT_ORDER = ("B", "E", "A", "D", "G", "C", "F")

_PITCH_SHARPS = (
    ("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0),
    ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0),
)
_PITCH_FLATS = (
    ("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0),
    ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0),
)

# Standard rhythmic primitives in quarter-note beats, ordered largest-first.
_PRIMITIVES: tuple[tuple[Fraction, str, bool], ...] = (
    (Fraction(4, 1), "whole", False),
    (Fraction(3, 1), "half", True),
    (Fraction(2, 1), "half", False),
    (Fraction(3, 2), "quarter", True),
    (Fraction(1, 1), "quarter", False),
    (Fraction(3, 4), "eighth", True),
    (Fraction(1, 2), "eighth", False),
    (Fraction(3, 8), "16th", True),
    (Fraction(1, 4), "16th", False),
    (Fraction(1, 8), "32nd", False),
)


def _key_signature_alters(fifths: int) -> dict[str, int]:
    alters = {step: 0 for step in "CDEFGAB"}
    if fifths > 0:
        for step in _SHARP_ORDER[:fifths]:
            alters[step] = 1
    elif fifths < 0:
        for step in _FLAT_ORDER[:-fifths]:
            alters[step] = -1
    return alters


def _spell_pitch(midi_note: int, fifths: int) -> tuple[str, int, int]:
    table = _PITCH_FLATS if fifths < 0 else _PITCH_SHARPS
    step, alter = table[midi_note % 12]
    octave = midi_note // 12 - 1
    return step, alter, octave


def _decompose_duration(beats: Fraction) -> list[tuple[Fraction, str, bool]]:
    """Split an arbitrary beat duration into standard tied notation primitives."""
    pieces: list[tuple[Fraction, str, bool]] = []
    remaining = beats
    while remaining > Fraction(1, 16):
        matched = False
        for dur, kind, dotted in _PRIMITIVES:
            if dur <= remaining:
                pieces.append((dur, kind, dotted))
                remaining -= dur
                matched = True
                break
        if not matched:
            break
    if not pieces:
        pieces.append((Fraction(1, 4), "16th", False))
    return pieces


def _accidental_text(alter: int) -> str:
    return {1: "sharp", -1: "flat", 0: "natural"}.get(alter, "natural")


def _compute_breaks(
    total_bars: int,
    bars_per_system: int | None,
    systems_per_page: int | None = 5,
) -> tuple[set[int], set[int]]:
    """Return (new_system_bars, new_page_bars) as 0-based measure indices."""
    if not bars_per_system or bars_per_system <= 0 or total_bars <= bars_per_system:
        return set(), set()
    counts: list[int] = []
    remaining = total_bars
    while remaining > 0:
        if remaining <= bars_per_system:
            counts.append(remaining)
            break
        counts.append(bars_per_system)
        remaining -= bars_per_system
    # Avoid a 1-2 bar orphan system: fold a single leftover bar into the previous
    # system (e.g. 5+1 -> 6) and split a 2-bar remainder evenly (e.g. 5+2 -> 4+3).
    if len(counts) >= 2 and counts[-1] == 1:
        last = counts.pop()
        counts[-1] += last
    elif len(counts) >= 2 and counts[-1] < min(3, bars_per_system):
        combined = counts[-2] + counts[-1]
        counts[-2] = (combined + 1) // 2
        counts[-1] = combined - counts[-2]

    system_starts: set[int] = set()
    page_starts: set[int] = set()
    cursor = 0
    for sys_idx, count in enumerate(counts[:-1], start=1):
        cursor += count
        if systems_per_page and systems_per_page > 0 and sys_idx % systems_per_page == 0:
            page_starts.add(cursor)
        else:
            system_starts.add(cursor)
    return system_starts, page_starts


def _build_part_xml(
    part_id: str,
    events: list[QuantizedEvent],
    total_bars: int,
    bar_beats: Fraction,
    time_signature: tuple[int, int],
    fifths: int,
    display_bpm: float,
    is_left_hand: bool,
    system_starts: set[int] | None = None,
    page_starts: set[int] | None = None,
) -> ET.Element:
    part_el = ET.Element("part", {"id": part_id})
    key_alters = _key_signature_alters(fifths)

    # Expand events into bar-local slices, splitting notes across barlines.
    bar_slices: dict[int, list[tuple[Fraction, Fraction, tuple[int, ...], bool, bool]]] = {
        b: [] for b in range(total_bars)
    }
    for ev in events:
        cur = Fraction(ev.onset_beats).limit_denominator(16)
        rem = Fraction(ev.duration_beats).limit_denominator(16)
        first_seg = True
        while rem > 0:
            bar_idx = int(cur // bar_beats)
            if bar_idx >= total_bars:
                break
            offset = cur - bar_idx * bar_beats
            space = bar_beats - offset
            seg = min(rem, space)
            will_continue = (rem - seg) > 0 and (bar_idx + 1) < total_bars
            bar_slices[bar_idx].append((offset, seg, ev.pitches, not first_seg, will_continue))
            cur += seg
            rem -= seg
            first_seg = False

    beam_group = Fraction(3, 2) if (time_signature[1] == 8 and time_signature[0] % 3 == 0) else Fraction(1, 1)
    beamable_types = {"eighth", "16th", "32nd"}

    for bar_idx in range(total_bars):
        m_el = ET.SubElement(part_el, "measure", {"number": str(bar_idx + 1)})
        if page_starts and bar_idx in page_starts:
            ET.SubElement(m_el, "print", {"new-page": "yes"})
        elif system_starts and bar_idx in system_starts:
            ET.SubElement(m_el, "print", {"new-system": "yes"})
        if bar_idx == 0:
            attrs = ET.SubElement(m_el, "attributes")
            ET.SubElement(attrs, "divisions").text = str(DIVISIONS)
            key_el = ET.SubElement(attrs, "key")
            ET.SubElement(key_el, "fifths").text = str(fifths)
            ET.SubElement(key_el, "mode").text = "major"
            time_el = ET.SubElement(attrs, "time")
            ET.SubElement(time_el, "beats").text = str(time_signature[0])
            ET.SubElement(time_el, "beat-type").text = str(time_signature[1])
            clef_el = ET.SubElement(attrs, "clef")
            ET.SubElement(clef_el, "sign").text = "F" if is_left_hand else "G"
            ET.SubElement(clef_el, "line").text = "4" if is_left_hand else "2"

            if not is_left_hand:
                direction = ET.SubElement(m_el, "direction", {"placement": "above"})
                dtype = ET.SubElement(direction, "direction-type")
                metro = ET.SubElement(dtype, "metronome", {"parentheses": "no"})
                ET.SubElement(metro, "beat-unit").text = "quarter"
                ET.SubElement(metro, "per-minute").text = f"{display_bpm:g}"
                ET.SubElement(direction, "sound", {"tempo": f"{display_bpm:g}"})

        slices = sorted(bar_slices[bar_idx], key=lambda s: s[0])
        if not slices:
            note_el = ET.SubElement(m_el, "note")
            ET.SubElement(note_el, "rest", {"measure": "yes"})
            ET.SubElement(note_el, "duration").text = str(int(bar_beats * DIVISIONS))
            ET.SubElement(note_el, "type").text = "whole"
        else:
            # Flatten bar into atomic notation pieces so we can assign beat-grouped <beam> tags.
            # Each entry: (is_rest, offset, piece_dur, kind, dotted, pitches, tie_stop, tie_start)
            pieces_in_bar: list[tuple[bool, Fraction, Fraction, str, bool, tuple[int, ...], bool, bool]] = []
            cursor = Fraction(0, 1)
            for offset, seg_dur, pitches, tie_stop, tie_start in slices:
                if offset > cursor:
                    r_cur = cursor
                    for piece_dur, kind, dotted in _decompose_duration(offset - cursor):
                        pieces_in_bar.append((True, r_cur, piece_dur, kind, dotted, (), False, False))
                        r_cur += piece_dur
                    cursor = offset
                segs = _decompose_duration(seg_dur)
                n_cur = offset
                for p_idx, (piece_dur, kind, dotted) in enumerate(segs):
                    seg_tie_stop = tie_stop if p_idx == 0 else True
                    seg_tie_start = tie_start if p_idx == len(segs) - 1 else True
                    pieces_in_bar.append((False, n_cur, piece_dur, kind, dotted, pitches, seg_tie_stop, seg_tie_start))
                    n_cur += piece_dur
                cursor = offset + seg_dur
            if cursor < bar_beats:
                r_cur = cursor
                for piece_dur, kind, dotted in _decompose_duration(bar_beats - cursor):
                    pieces_in_bar.append((True, r_cur, piece_dur, kind, dotted, (), False, False))
                    r_cur += piece_dur

            # Compute primary beam states ("begin", "continue", "end") per beat group.
            beam_states: list[str | None] = [None] * len(pieces_in_bar)
            idx = 0
            while idx < len(pieces_in_bar):
                is_rest, off, _, kind, *_ = pieces_in_bar[idx]
                if not is_rest and kind in beamable_types:
                    grp = int(off // beam_group)
                    end = idx + 1
                    while end < len(pieces_in_bar):
                        n_rest, n_off, _, n_kind, *_ = pieces_in_bar[end]
                        if not n_rest and n_kind in beamable_types and int(n_off // beam_group) == grp:
                            end += 1
                        else:
                            break
                    if end - idx >= 2:
                        beam_states[idx] = "begin"
                        for k in range(idx + 1, end - 1):
                            beam_states[k] = "continue"
                        beam_states[end - 1] = "end"
                    idx = end
                else:
                    idx += 1

            bar_state: dict[tuple[str, int], int] = {}
            for p_idx, (is_rest, _, piece_dur, kind, dotted, pitches, seg_tie_stop, seg_tie_start) in enumerate(pieces_in_bar):
                if is_rest:
                    note_el = ET.SubElement(m_el, "note")
                    ET.SubElement(note_el, "rest")
                    ET.SubElement(note_el, "duration").text = str(int(piece_dur * DIVISIONS))
                    ET.SubElement(note_el, "type").text = kind
                    if dotted:
                        ET.SubElement(note_el, "dot")
                    continue

                for n_idx, midi_note in enumerate(pitches):
                    step, alter, octave = _spell_pitch(midi_note, fifths)
                    note_el = ET.SubElement(m_el, "note")
                    if n_idx > 0:
                        ET.SubElement(note_el, "chord")

                    pitch_el = ET.SubElement(note_el, "pitch")
                    ET.SubElement(pitch_el, "step").text = step
                    if alter != 0:
                        ET.SubElement(pitch_el, "alter").text = str(alter)
                    ET.SubElement(pitch_el, "octave").text = str(octave)

                    ET.SubElement(note_el, "duration").text = str(int(piece_dur * DIVISIONS))
                    if seg_tie_stop:
                        ET.SubElement(note_el, "tie", {"type": "stop"})
                    if seg_tie_start:
                        ET.SubElement(note_el, "tie", {"type": "start"})
                    ET.SubElement(note_el, "type").text = kind
                    if dotted:
                        ET.SubElement(note_el, "dot")

                    key_state = bar_state.get((step, octave), key_alters[step])
                    if not seg_tie_stop and alter != key_state:
                        ET.SubElement(note_el, "accidental").text = _accidental_text(alter)
                        bar_state[(step, octave)] = alter
                    elif seg_tie_stop and alter != key_state:
                        bar_state[(step, octave)] = alter

                    if n_idx == 0 and beam_states[p_idx] is not None:
                        ET.SubElement(note_el, "beam", {"number": "1"}).text = beam_states[p_idx]

                    if seg_tie_stop or seg_tie_start:
                        notations = ET.SubElement(note_el, "notations")
                        if seg_tie_stop:
                            ET.SubElement(notations, "tied", {"type": "stop"})
                        if seg_tie_start:
                            ET.SubElement(notations, "tied", {"type": "start"})

        if bar_idx == total_bars - 1:
            barline = ET.SubElement(m_el, "barline", {"location": "right"})
            ET.SubElement(barline, "bar-style").text = "light-heavy"

    return part_el


def export_musicxml(
    quantized: list[QuantizedEvent],
    output_path: str | Path,
    bpm: float,
    time_signature: tuple[int, int] = (4, 4),
    fifths: int = 0,
    title: str = "Piano Score",
    subtitle: str = "",
    composer: str = "",
    arranger: str = "",
    no_first_indent: bool = True,
    bars_per_system: int | None = 5,
    systems_per_page: int | None = 5,
) -> Path:
    """Export quantized events as a clean two-staff piano MusicXML 4.0 document."""
    out = Path(output_path)
    bar_beats = Fraction(time_signature[0] * 4, time_signature[1])
    if quantized:
        max_beat = max(e.onset_beats + e.duration_beats for e in quantized)
    else:
        max_beat = float(bar_beats)
    total_bars = max(1, math.ceil(Fraction(max_beat).limit_denominator(16) / bar_beats))
    system_starts, page_starts = _compute_breaks(total_bars, bars_per_system, systems_per_page)

    root = ET.Element("score-partwise", {"version": "4.0"})

    work = ET.SubElement(root, "work")
    ET.SubElement(work, "work-title").text = title
    ET.SubElement(root, "movement-title").text = title

    ident = ET.SubElement(root, "identification")
    if composer:
        ET.SubElement(ident, "creator", {"type": "composer"}).text = composer
    if arranger:
        ET.SubElement(ident, "creator", {"type": "arranger"}).text = arranger
    enc = ET.SubElement(ident, "encoding")
    ET.SubElement(enc, "software").text = "piano_tutorial_to_midi/midi_to_score"
    ET.SubElement(enc, "supports", {"element": "accidental", "type": "yes"})
    ET.SubElement(enc, "supports", {"element": "beam", "type": "yes"})

    defaults = ET.SubElement(root, "defaults")
    scaling = ET.SubElement(defaults, "scaling")
    ET.SubElement(scaling, "millimeters").text = "7"
    ET.SubElement(scaling, "tenths").text = "40"
    if no_first_indent:
        sys_layout = ET.SubElement(defaults, "system-layout")
        sys_margins = ET.SubElement(sys_layout, "system-margins")
        ET.SubElement(sys_margins, "left-margin").text = "0"
        ET.SubElement(sys_margins, "right-margin").text = "0"

    # Page-1 header credits (MuseScore-like centered title/subtitle, right-aligned author).
    credits: list[tuple[str, str, str, str, str, str]] = [
        ("title", title, "center", "600", "2845", "22"),
    ]
    if subtitle:
        credits.append(("subtitle", subtitle, "center", "600", "2790", "12"))
    if composer:
        credits.append(("composer", composer, "right", "1140", "2735", "11"))
    if arranger:
        credits.append(("arranger", arranger, "right", "1140", "2695" if composer else "2735", "10"))

    for ctype, text, justify, dx, dy, fsize in credits:
        cr = ET.SubElement(root, "credit", {"page": "1"})
        ET.SubElement(cr, "credit-type").text = ctype
        cw = ET.SubElement(
            cr,
            "credit-words",
            {
                "default-x": dx,
                "default-y": dy,
                "justify": justify,
                "valign": "top",
                "font-size": fsize,
            },
        )
        cw.text = text

    part_list = ET.SubElement(root, "part-list")
    group_start = ET.SubElement(part_list, "part-group", {"number": "1", "type": "start"})
    ET.SubElement(group_start, "group-symbol").text = "brace"
    ET.SubElement(group_start, "group-barline").text = "yes"

    for pid, label in (("P1", "Right hand"), ("P2", "Left hand")):
        sp = ET.SubElement(part_list, "score-part", {"id": pid})
        pn = ET.SubElement(sp, "part-name")
        pa = ET.SubElement(sp, "part-abbreviation")
        if no_first_indent:
            pn.text = ""
            pn.set("print-object", "no")
            pa.text = ""
            pa.set("print-object", "no")
        else:
            pn.text = label
            pa.text = "RH" if pid == "P1" else "LH"

    ET.SubElement(part_list, "part-group", {"number": "1", "type": "stop"})

    rh_events = [e for e in quantized if e.hand == "right"]
    lh_events = [e for e in quantized if e.hand == "left"]
    root.append(
        _build_part_xml(
            "P1", rh_events, total_bars, bar_beats, time_signature, fifths, bpm,
            is_left_hand=False, system_starts=system_starts, page_starts=page_starts,
        )
    )
    root.append(
        _build_part_xml(
            "P2", lh_events, total_bars, bar_beats, time_signature, fifths, bpm,
            is_left_hand=True, system_starts=system_starts, page_starts=page_starts,
        )
    )

    ET.indent(root, space="  ")
    tree = ET.ElementTree(root)
    tree.write(str(out), encoding="utf-8", xml_declaration=True)
    return out

"""Unit tests for midi_to_score quantization and MusicXML export."""

from fractions import Fraction
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

import mido

from midi_to_score.musicxml_exporter import _decompose_duration, export_musicxml
from midi_to_score.quantizer import (
    NoteEvent,
    estimate_key_fifths,
    export_quantized_midi,
    extract_note_events,
    fit_beat_grid,
    quantize_events,
    transpose_events,
)


class QuantizerTests(unittest.TestCase):
    def test_fit_beat_grid_recovers_fractional_bpm(self):
        # Simulate left-hand chords spaced at exact 77.5 BPM (2 beats = 1.548387s) with 1.60s intro offset
        # plus small frame-level jitter (+-12 ms).
        period = 120.0 / 77.5
        t0 = 1.60
        events = []
        for idx in range(24):
            jitter = 0.01 if idx % 2 else -0.008
            st = t0 + idx * period + jitter
            for pitch in (52, 55, 59):
                events.append(NoteEvent(st, st + 1.15, pitch, 60, "left"))

        fitted_bpm, fitted_t0 = fit_beat_grid(events, fallback_bpm=78.0)
        self.assertAlmostEqual(fitted_bpm, 77.5, delta=0.05)
        self.assertAlmostEqual(fitted_t0, t0, delta=0.02)

    def test_fit_beat_grid_supports_3_4_waltz_bars(self):
        # 1 bar of 3/4 at 90 BPM = 2.000s -> must recover 90.0 BPM (3 beats/chord), not 60.0 BPM.
        period = 2.0
        events = [
            NoteEvent(2.0 + i * period, 2.0 + (i + 1) * period - 0.02, 50, 60, "left")
            for i in range(12)
        ]
        fitted_bpm, fitted_t0 = fit_beat_grid(events, fallback_bpm=90.0)
        self.assertAlmostEqual(fitted_bpm, 90.0, delta=0.05)
        self.assertAlmostEqual(fitted_t0, 2.0, delta=0.02)

    def test_transpose_and_quantize_closes_blink_gaps(self):
        # Two repeated right-hand G4 notes separated by a 2-frame (33 ms) Synthesia blink gap at 77.5 BPM.
        beat_sec = 60.0 / 77.5
        events = [
            NoteEvent(1.60, 1.60 + beat_sec - 0.033, 79, 60, "right"),
            NoteEvent(1.60 + beat_sec, 1.60 + 2 * beat_sec - 0.02, 79, 60, "right"),
            NoteEvent(1.60, 1.60 + 1.5 * beat_sec, 64, 60, "left"),
            NoteEvent(1.60 + 2 * beat_sec, 1.60 + 3.5 * beat_sec, 62, 60, "left"),
        ]
        transposed = transpose_events(events, -12)
        self.assertEqual([e.pitch for e in transposed], [67, 67, 52, 50])

        quantized = quantize_events(transposed, grid_bpm=77.5, t0=1.60, grid_step_beats=0.25)
        rh = [e for e in quantized if e.hand == "right"]
        lh = [e for e in quantized if e.hand == "left"]
        self.assertEqual([(e.onset_beats, e.duration_beats) for e in rh], [(0.0, 1.0), (1.0, 1.0)])
        self.assertEqual([(e.onset_beats, e.duration_beats) for e in lh], [(0.0, 2.0), (2.0, 1.5)])

    def test_estimate_key_fifths_g_major(self):
        # E minor / G major progression: Em (E-G-B), D (D-F#-A), C (C-E-G)
        notes = [52, 55, 59, 50, 54, 57, 48, 52, 55, 67, 71, 74, 66]
        events = [NoteEvent(i * 0.5, (i + 1) * 0.5, p, 60, "right") for i, p in enumerate(notes)]
        self.assertEqual(estimate_key_fifths(events), 1)

    def test_duration_decomposition_splits_non_single_values(self):
        self.assertEqual(
            [dur for dur, _, _ in _decompose_duration(Fraction(5, 2))],
            [Fraction(2, 1), Fraction(1, 2)],
        )
        self.assertEqual(
            [dur for dur, _, _ in _decompose_duration(Fraction(7, 2))],
            [Fraction(3, 1), Fraction(1, 2)],
        )

    def test_musicxml_export_no_first_indent_and_clean_accidentals(self):
        events = [
            NoteEvent(0.0, 0.75, 67, 60, "right"),  # G4 (no natural sign in G major)
            NoteEvent(0.8, 1.55, 66, 60, "right"),  # F#4 (in G major key sig, no sharp sign)
            NoteEvent(1.6, 2.35, 65, 60, "right"),  # F4 natural (needs natural sign)
            NoteEvent(0.0, 1.5, 52, 60, "left"),    # E3
            NoteEvent(0.0, 1.5, 55, 60, "left"),    # G3
            NoteEvent(0.0, 1.5, 59, 60, "left"),    # B3
        ]
        quantized = quantize_events(events, grid_bpm=75.0, t0=0.0, grid_step_beats=0.25)

        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "score.musicxml"
            mid_path = Path(tmp) / "clean.mid"
            export_quantized_midi(quantized, mid_path, bpm=75.0)
            export_musicxml(
                quantized,
                xml_path,
                bpm=75.0,
                fifths=1,
                title="Thousand Miles",
                subtitle="Piano Tutorial",
                composer="The Kid LAROI",
                arranger="Arr. MUSICHELPDUDE {MHD}",
                no_first_indent=True,
            )

            # Verify MIDI round-trip
            reloaded, bpm, _ = extract_note_events(mid_path)
            self.assertAlmostEqual(bpm, 75.0, delta=0.1)
            self.assertEqual(len(reloaded), 6)

            # Verify MusicXML structure
            root = ET.parse(xml_path).getroot()
            self.assertEqual(root.findtext("./work/work-title"), "Thousand Miles")
            self.assertEqual(root.findtext("./identification/creator[@type='composer']"), "The Kid LAROI")
            self.assertEqual(root.findtext("./defaults/system-layout/system-margins/left-margin"), "0")
            self.assertEqual(root.find("./part-list/score-part/part-name").get("print-object"), "no")

            clefs = [(c.findtext("sign"), c.findtext("line")) for c in root.findall(".//clef")]
            self.assertEqual(clefs, [("G", "2"), ("F", "4")])

            rh_accidentals = [n.findtext("accidental") for n in root.findall("./part[@id='P1']//note[pitch]")]
            self.assertEqual(rh_accidentals, [None, None, "natural"])

    def test_musicxml_beams_eighth_pairs_and_whole_bar_rests(self):
        # 4 eighth notes in bar 1 RH, bar 2 RH has notes while bar 2 LH is empty (needs measure rest).
        events = [
            NoteEvent(0.0, 0.45, 78, 60, "right"),
            NoteEvent(0.5, 0.95, 73, 60, "right"),
            NoteEvent(1.0, 1.45, 78, 60, "right"),
            NoteEvent(1.5, 1.95, 73, 60, "right"),
            NoteEvent(3.0, 4.0, 74, 60, "right"),
            NoteEvent(0.0, 2.9, 50, 60, "left"),
        ]
        quantized = quantize_events(events, grid_bpm=60.0, t0=0.0, grid_step_beats=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "waltz.musicxml"
            export_musicxml(quantized, xml_path, bpm=105.0, time_signature=(3, 4), fifths=2)
            root = ET.parse(xml_path).getroot()
            beams = [b.text for b in root.findall("./part[@id='P1']/measure[@number='1']//beam")]
            self.assertEqual(beams, ["begin", "end", "begin", "end"])
            lh_m2_rest = root.find("./part[@id='P2']/measure[@number='2']/note/rest")
            self.assertIsNotNone(lh_m2_rest)
            self.assertEqual(lh_m2_rest.get("measure"), "yes")

    def test_musicxml_system_and_page_breaks_every_five(self):
        # 55 bars with 5 bars/system and 5 systems/page -> 11 systems, page break at bars 26 and 51.
        events = [
            NoteEvent(i * 3.0, i * 3.0 + 1.0, 67, 60, "right")
            for i in range(55)
        ]
        quantized = quantize_events(events, grid_bpm=60.0, t0=0.0, grid_step_beats=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "breaks.musicxml"
            export_musicxml(
                quantized, xml_path, bpm=105.0, time_signature=(3, 4),
                bars_per_system=5, systems_per_page=5,
            )
            root = ET.parse(xml_path).getroot()
            new_sys = [int(m.get("number")) for m in root.findall("./part[@id='P1']/measure") if m.find("print[@new-system='yes']") is not None]
            new_pg = [int(m.get("number")) for m in root.findall("./part[@id='P1']/measure") if m.find("print[@new-page='yes']") is not None]
            self.assertEqual(new_sys, [6, 11, 16, 21, 31, 36, 41, 46])
            self.assertEqual(new_pg, [26, 51])

        # 56 bars with 5/system -> folds bar 56 into the 11th system (bars 51..56), no 1-bar orphan.
        events_56 = [NoteEvent(i * 3.0, i * 3.0 + 1.0, 67, 60, "right") for i in range(56)]
        q56 = quantize_events(events_56, grid_bpm=60.0, t0=0.0, grid_step_beats=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            xml56 = Path(tmp) / "breaks56.musicxml"
            export_musicxml(q56, xml56, bpm=105.0, time_signature=(3, 4), bars_per_system=5, systems_per_page=5)
            root56 = ET.parse(xml56).getroot()
            new_sys56 = [int(m.get("number")) for m in root56.findall("./part[@id='P1']/measure") if m.find("print[@new-system='yes']") is not None]
            new_pg56 = [int(m.get("number")) for m in root56.findall("./part[@id='P1']/measure") if m.find("print[@new-page='yes']") is not None]
            self.assertEqual(new_sys56, [6, 11, 16, 21, 31, 36, 41, 46])
            self.assertEqual(new_pg56, [26, 51])

    def test_extend_final_measure_to_margin_preserves_notes(self):
        from midi_to_score.pdf_renderer import _extend_final_measure_to_margin

        sample_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 21000 24400">'
            '<g class="system"><g class="measure"><g class="staff">'
            '<path d="M14000 450 L18603 450"/>'
            '</g></g></g>'
            '<g class="system"><g class="measure" id="last"><g class="staff">'
            '<path d="M11353 9270 L12398 9270"/>'
            '<g class="layer"><g class="note" id="n1"/></g>'
            '</g><g class="barLine"><path d="M12353 9270 L12353 9990"/></g></g></g>'
            "</svg>"
        )
        out = _extend_final_measure_to_margin(sample_svg)
        root = ET.fromstring(out)
        ns = {"s": "http://www.w3.org/2000/svg"}
        last_m = root.findall(".//s:g[@class='system']", ns)[-1].find("./s:g[@class='measure']", ns)
        self.assertEqual(last_m.find("./s:g[@class='staff']/s:path", ns).get("d"), "M11353 9270 L18603 9270")
        self.assertEqual(last_m.find("./s:g[@class='barLine']", ns).get("transform"), "translate(6205, 0)")
        self.assertIsNotNone(last_m.find(".//s:g[@id='n1']", ns))


if __name__ == "__main__":
    unittest.main()

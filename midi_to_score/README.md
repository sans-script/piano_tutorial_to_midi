# MIDI Post-Processor & Sheet Music Exporter

Standalone post-processing tools for MIDI files generated from falling-note piano tutorials (Synthesia).  
This package lives alongside the main application without modifying its existing code.

## Why raw tutorial MIDI needs post-processing

When extracting MIDI frame-by-frame from a 60 fps piano tutorial video, raw output often causes confusing notation in score editors (especially **MuseScore 4**, which removed MuseScore 3's granular MIDI import panel):

1. **Octave offset:** If the first key octave was left at the default (`A2` instead of `A1`), both hands shift up by `+12` semitones and render in treble clef instead of treble + bass.
2. **Leading silence:** A 1–2 second pause before the first note shifts every measure out of phase with the downbeat.
3. **Fractional tempo drift:** Tutorial videos frequently run at fractional tempos (e.g. `77.5 BPM` / `155.0 BPM`), whereas integer BPM estimation (e.g. `78` or `75`) slowly drifts out of sync over several minutes.
4. **Frame-blink micro-gaps:** Repeated notes briefly unlight for 1–3 frames (`17–50 ms`) in Synthesia; raw MIDI importers convert these gaps into `1/32` or `1/64` rests and spurious tuplets.
5. **First-system indentation & courtesy accidentals:** Standard MusicXML exports indent system 1 for part labels and may include redundant natural signs.

## What `midi_to_score` does

- **Octave transposition (`--transpose`):** Shifts MIDI pitches cleanly (e.g. `-12` semitones).
- **Fractional beat-grid regression (`fit_beat_grid`):** Fits left-hand chord onsets to recover the exact fractional pulse and downbeat anchor `t0`, eliminating cumulative drift.
- **Rhythmic quantization (`quantize_events`):** Snaps onsets and durations to a clean grid (default `0.25` beat = 16th note), closes short Synthesia key-blink gaps, and keeps genuine rests intact.
- **Clean quantized MIDI (`--midi-out`):** Writes a Type-1 MIDI file (`Right hand` / `Left hand`) that imports cleanly even into MuseScore 4.
- **Pure-Python MusicXML 4.0 export (`--musicxml-out`):**
  - Treble + Bass piano grand staff (`brace`), inferred key signature, beat-grouped beams, whole-measure rests, and bar-scoped accidental tracking (no redundant naturals).
  - Automatic barline splitting with proper `<tie>` / `<tied>` notation.
  - Zero first-system indentation (`left-margin = 0`, hidden `part-name`) by default.
  - Supports `--time-signature` override (e.g. `3/4`) and `--grid-bpm` separation from display `--bpm`.
  - Populates title, subtitle, composer, and arranger directly or from a YouTube tutorial link (`--youtube-url`).
- **Optional MuseScore-style A4 PDF engraving (`--pdf-out`):** Renders MusicXML to PDF via `verovio` (using the `Leland` music font, centered title/subtitle, right-aligned author, and alternating top page numbers) and headless Edge/Chrome (if `verovio` is installed).

## Usage

Run from the repository root using the project virtual environment:

```bash
python -m midi_to_score "path/to/input.mid" \
  --transpose -12 \
  --bpm 75 \
  --title "Thousand Miles" \
  --composer "The Kid LAROI" \
  --arranger "Arr. MUSICHELPDUDE {MHD}" \
  --midi-out "path/to/clean.mid" \
  --musicxml-out "path/to/score.musicxml"
```

Or pull title and author metadata automatically from the tutorial URL:

```bash
python -m midi_to_score "path/to/input.mid" \
  --bpm 75 \
  --youtube-url "https://youtu.be/1UjAMrfM_4k" \
  --musicxml-out "path/to/score.musicxml"
```

## Tests

```bash
python -m unittest midi_to_score.test_quantizer -v
```

"""Command-line interface to quantize tutorial MIDI files and export clean MusicXML/PDF."""

from __future__ import annotations

import argparse
from pathlib import Path
import re

from midi_to_score.musicxml_exporter import export_musicxml
from midi_to_score.quantizer import (
    estimate_key_fifths,
    export_quantized_midi,
    extract_note_events,
    fit_beat_grid,
    quantize_events,
    transpose_events,
)


def fetch_youtube_metadata(url: str) -> tuple[str, str, str]:
    """Fetch title, composer/artist, and arranger/channel from a YouTube tutorial URL."""
    import yt_dlp

    options = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
    with yt_dlp.YoutubeDL(options) as downloader:
        info = downloader.extract_info(url, download=False)

    raw_title = (info.get("title") or "").strip()
    channel = (info.get("channel") or info.get("uploader") or "").strip()
    cleaned = re.sub(r"\s*[-|]\s*piano\s*tutorial.*$", "", raw_title, flags=re.IGNORECASE).strip()
    if " - " in cleaned:
        artist, song = [part.strip() for part in cleaned.split(" - ", 1)]
    else:
        artist, song = (info.get("artist") or "").strip(), cleaned or raw_title
    arranger = f"Arr. {channel}" if channel else ""
    return song or "Piano Score", artist, arranger


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="midi_to_score",
        description="Quantize Synthesia-derived MIDI files and export clean MusicXML/PDF sheet music.",
    )
    parser.add_argument("input_midi", type=Path, help="Path to the input .mid file.")
    parser.add_argument("--transpose", type=int, default=0, help="Semitones to transpose (e.g. -12 for -1 octave).")
    parser.add_argument(
        "--grid-bpm",
        type=float,
        default=None,
        help="Exact fractional tempo for beat alignment (auto-fitted from chord onsets if omitted).",
    )
    parser.add_argument(
        "--bpm",
        type=float,
        default=None,
        help="Display/export BPM (defaults to the fitted grid BPM).",
    )
    parser.add_argument(
        "--time-signature",
        default=None,
        help="Override MIDI time signature, e.g. 3/4 or 4/4 (defaults to input MIDI meter).",
    )
    parser.add_argument(
        "--grid-step",
        type=float,
        default=0.25,
        help="Quantization grid in quarter-note beats (default: 0.25 = 16th note).",
    )
    parser.add_argument(
        "--no-align-start",
        action="store_true",
        help="Keep leading silence before the first note instead of aligning bar 1 to t0.",
    )
    parser.add_argument("--midi-out", type=Path, default=None, help="Output path for the quantized .mid file.")
    parser.add_argument("--musicxml-out", type=Path, default=None, help="Output path for the .musicxml score.")
    parser.add_argument("--pdf-out", type=Path, default=None, help="Output path for an A4 PDF (requires verovio).")
    parser.add_argument("--title", default=None, help="Score title.")
    parser.add_argument("--subtitle", default="Piano Tutorial", help="Score subtitle (default: 'Piano Tutorial').")
    parser.add_argument("--composer", default=None, help="Composer / original artist name.")
    parser.add_argument("--arranger", default=None, help="Arranger credit.")
    parser.add_argument("--youtube-url", default=None, help="Optional YouTube URL to populate title and author.")
    parser.add_argument(
        "--bars-per-system",
        type=int,
        default=5,
        help="Measures per system for consistent bar widths (0 for automatic, default: 5).",
    )
    parser.add_argument(
        "--indent-first-system",
        action="store_true",
        help="Keep default first-system indentation and staff labels (disabled by default).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    events, file_bpm, time_signature = extract_note_events(args.input_midi)
    if not events:
        raise SystemExit(f"No note events found in {args.input_midi}")

    if args.time_signature:
        try:
            num, den = (int(part) for part in args.time_signature.split("/", 1))
            if num <= 0 or den <= 0:
                raise ValueError
            time_signature = (num, den)
        except ValueError as exc:
            raise SystemExit(f"Invalid --time-signature '{args.time_signature}', expected e.g. 3/4.") from exc

    if args.transpose:
        events = transpose_events(events, args.transpose)

    fitted_bpm, fitted_t0 = fit_beat_grid(events, fallback_bpm=file_bpm)
    grid_bpm = args.grid_bpm or fitted_bpm
    display_bpm = args.bpm or grid_bpm
    t0 = 0.0 if args.no_align_start else fitted_t0

    quantized = quantize_events(events, grid_bpm=grid_bpm, t0=t0, grid_step_beats=args.grid_step)
    fifths = estimate_key_fifths(events)

    title = args.title or args.input_midi.stem
    composer = args.composer or ""
    arranger = args.arranger or ""
    if args.youtube_url:
        yt_title, yt_composer, yt_arranger = fetch_youtube_metadata(args.youtube_url)
        title = args.title or yt_title
        composer = args.composer or yt_composer
        arranger = args.arranger or yt_arranger

    stem_path = args.input_midi.with_suffix("")
    midi_out = args.midi_out
    xml_out = args.musicxml_out
    if midi_out is None and xml_out is None and args.pdf_out is None:
        midi_out = Path(f"{stem_path}_quantized.mid")
        xml_out = Path(f"{stem_path}.musicxml")

    if midi_out is not None:
        export_quantized_midi(quantized, midi_out, bpm=display_bpm, time_signature=time_signature)
        print(f"Saved quantized MIDI: {midi_out} (grid={grid_bpm:g} BPM, display={display_bpm:g} BPM)")

    if xml_out is not None or args.pdf_out is not None:
        target_xml = xml_out or Path(f"{stem_path}.musicxml")
        export_musicxml(
            quantized,
            target_xml,
            bpm=display_bpm,
            time_signature=time_signature,
            fifths=fifths,
            title=title,
            subtitle=args.subtitle.replace("\\n", "\n"),
            composer=composer,
            arranger=arranger,
            no_first_indent=not args.indent_first_system,
            bars_per_system=args.bars_per_system or None,
        )
        print(f"Saved MusicXML: {target_xml} (fifths={fifths:+d}, indent={args.indent_first_system})")

        if args.pdf_out is not None:
            from midi_to_score.pdf_renderer import _format_author_lines, render_pdf

            author_lines = _format_author_lines(composer, arranger)
            render_pdf(
                target_xml,
                args.pdf_out,
                title=title,
                subtitle=args.subtitle.replace("\\n", "\n"),
                author="\n".join(author_lines),
                bars_per_system=args.bars_per_system or None,
            )
            print(f"Saved PDF: {args.pdf_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# Piano Tutorial to MIDI

Turn a "falling notes" piano tutorial video (the Synthesia style you see on YouTube) into a MIDI file, with the left and right hands on separate tracks.

![Drag over the keyboard, every key is detected, then sample the hand colors](docs/images/detect.gif)

> This is a fork of [evanraalte/piano_tutorial_to_midi](https://github.com/evanraalte/piano_tutorial_to_midi) by Erik van Raalte, who wrote the original idea and converter. This fork replaces the Qt interface with a WebView app and reworks the key detection; see [What changed in this fork](#what-changed-in-this-fork).

## Features

- Automatic keyboard detection: drag a box over the keys and every white and black key is found, with the first note guessed for you.
- Left/right hand split by the color of the lit keys (four colors: black and white keys for each hand).
- Live preview of what is detected while converting, plus a cancel button.
- Convert the whole video or only a range (set start/end on the timeline).
- Tempo detected from the notes, or typed in yourself; time signature of your choice.
- Paste a YouTube link instead of opening a file.
- Play the resulting MIDI right inside the app.

## Install

You need **Python 3.11 or newer**.

```bash
git clone https://github.com/sans-script/piano_tutorial_to_midi.git
cd piano_tutorial_to_midi
python -m venv .venv
```

Activate the virtual environment and install the dependencies:

| System | Activate | Install |
| --- | --- | --- |
| Windows (PowerShell) | `.venv\Scripts\Activate.ps1` | `pip install -r requirements.txt` |
| macOS | `source .venv/bin/activate` | `pip install -r requirements.txt` |
| Linux | `source .venv/bin/activate` | `pip install -r requirements.txt "pywebview[qt]"` |

Then start the app:

```bash
python main.py
```

Notes:

- **Windows** uses the Microsoft Edge WebView2 runtime, which ships with Windows 11. On Windows 10, install it from [Microsoft](https://developer.microsoft.com/microsoft-edge/webview2/) if the window stays blank.
- **Linux** needs a WebView backend; the Qt one above is the simplest. See the [pywebview docs](https://pywebview.flowrl.com/guide/installation.html) for GTK instead.
- The app is developed and tested on Windows. macOS and Linux should work through pywebview but have not been tested yet; reports are welcome.
- YouTube links are downloaded with [yt-dlp](https://github.com/yt-dlp/yt-dlp). If YouTube changes something and downloads start failing, update it with `pip install -U yt-dlp`. Having [Node.js](https://nodejs.org/) installed helps yt-dlp see every video format.

## Usage

Want to try it first? Open [`docs/sample.mp4`](docs/sample.mp4), a short synthetic tutorial made for testing.

1. **Open a video**, or paste a YouTube link in the top bar and press **Load**.
2. **Keyboard.** Scrub the timeline to a frame where the keyboard is clearly visible, then drag a box from just above the black keys down to the bottom edge of the white keys. The detected keys are painted over the video (white keys in yellow, black keys in magenta), as in the animation above.
3. **First key.** Check the note and octave of the leftmost key. The note is detected; the octave usually needs a look (count the C keys).
4. **Key colors.** Click one of the four color slots, then click a lit key of that kind in the video. Do this for the left/right hand on a black key and on a white key. If one hand never plays a black key, scrub until it does.
5. **Export.** Pick the time signature, leave the tempo empty to detect it (or type it), optionally set a range, choose where to save, and press **Convert**.

![Converting with the live detection preview](docs/images/convert.gif)

When it finishes you can play the MIDI in the app, or open it in any DAW or notation program (MuseScore, etc.).

![Finished conversion](docs/images/done.png)

### Tips

- If a key is missed during conversion, sample its color again on a frame where that key is lit: glows and gradients make some videos vary a lot between keys.
- Tempo detection can land on half or double the real tempo (60 vs 120 is genuinely ambiguous from note timing alone). If the bars look wrong in your notation program, type the tempo you expect and convert again. Changing the tempo never moves the notes in time, it only moves the bar lines.
- Only download and convert videos you have the right to use.

## How it works

1. **Key detection** (`modules/video_analyzer.py`): inside your selection it finds the ivory rows, fits a regular grid to the thin separators between white keys, then finds black keys between them, using the 2-3 black key pattern of an octave to fill in black keys that are lit at that moment.
2. **Note detection** (`modules/midi_converter.py`): for every frame, the middle of each key is compared in HLS color space with the four sampled colors. A key that matches turns into a `note_on` on that hand's track; when it stops matching, a `note_off`.
3. **Tempo** (`estimate_bpm`): the note onsets are autocorrelated to find the beat. The MIDI timing is then rescaled to that tempo, so notes stay exactly where they were played.

Run the small color-matching check with `python test_color_match.py`.

## What changed in this fork

- New interface built with [pywebview](https://pywebview.flowrl.com/) (HTML/CSS/JS) instead of PySide6/Qt.
- Rewritten keyboard detection that adapts to the key size, instead of fixed pixel widths.
- Color matching fixes (the hue scale bug that made one hand go undetected) and sampling of the key center only.
- Conversion range, cancel button, tempo detection and editing, YouTube links, live preview, built-in MIDI playback.

## Credits and license

The original project, idea and converter are by [Erik van Raalte](https://github.com/evanraalte), with a contribution from [Rapptz](https://github.com/Rapptz). The original repository does not include a license, so this fork does not add one either. If you want to reuse the code beyond GitHub's forking terms, please ask the original author.

import ctypes
import sys
from pathlib import Path
from threading import Event, Thread

import mido


class MidiPlaybackWorker(Thread):
    def __init__(self, midi_path: Path, on_finished=None):
        super().__init__(name="midi-playback", daemon=True)
        self.midi_path = Path(midi_path)
        self.on_finished = on_finished
        self.stop_requested = Event()

    def stop(self):
        self.stop_requested.set()

    def run(self):
        if sys.platform != "win32":
            self._finish("MIDI playback is currently available on Windows only.")
            return

        midi_out = None
        winmm = None
        result_message = "Playback finished."
        try:
            midi_file = mido.MidiFile(self.midi_path)
            winmm = ctypes.WinDLL("winmm")
            midi_out = ctypes.c_void_p()
            winmm.midiOutOpen.argtypes = [
                ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint, ctypes.c_size_t,
                ctypes.c_size_t, ctypes.c_uint,
            ]
            winmm.midiOutOpen.restype = ctypes.c_uint
            winmm.midiOutShortMsg.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            winmm.midiOutShortMsg.restype = ctypes.c_uint
            winmm.midiOutClose.argtypes = [ctypes.c_void_p]
            winmm.midiOutClose.restype = ctypes.c_uint

            result = winmm.midiOutOpen(ctypes.byref(midi_out), 0xFFFFFFFF, 0, 0, 0)
            if result != 0:
                raise RuntimeError(f"Windows could not open a MIDI output device (error {result}).")

            tempo = 500_000
            ticks_per_beat = midi_file.ticks_per_beat
            for message in midi_file.merged_track:
                if self.stop_requested.is_set():
                    result_message = "Playback stopped."
                    break

                delay_seconds = message.time * tempo / (ticks_per_beat * 1_000_000)
                if self.stop_requested.wait(delay_seconds):
                    result_message = "Playback stopped."
                    break

                if message.is_meta:
                    if message.type == "set_tempo":
                        tempo = message.tempo
                    continue

                data = message.bytes()
                if not data or data[0] >= 0xF0:
                    continue
                packed_message = data[0] | ((data[1] if len(data) > 1 else 0) << 8)
                if len(data) > 2:
                    packed_message |= data[2] << 16
                result = winmm.midiOutShortMsg(midi_out, packed_message)
                if result != 0:
                    raise RuntimeError(f"Windows MIDI playback failed (error {result}).")
        except Exception as error:
            result_message = f"Could not play the MIDI file: {error}"
        finally:
            if midi_out is not None and midi_out.value and winmm is not None:
                for channel in range(16):
                    all_notes_off = 0xB0 | channel | (123 << 8)
                    winmm.midiOutShortMsg(midi_out, all_notes_off)
                winmm.midiOutClose(midi_out)
            self._finish(result_message)

    def _finish(self, message: str) -> None:
        if self.on_finished is not None:
            self.on_finished(message)

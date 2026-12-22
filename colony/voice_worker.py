"""Kokoro, kept loaded: one JSON line in ({"text", "voice", "mix", "lang", "out"}, and for a regional voice "changes"),
one line out (the WAV written, or an error). Run by the board with the Python of colony's voice folder, which has kokoro-onnx; it imports nothing of colony's."""
import json
import re
import sys
import zipfile

import numpy
import onnxruntime
import soundfile
from kokoro_onnx import Kokoro
from kokoro_onnx.session import resolve_providers

LEAD = 0.2
PEAK = 0.9                     # louder than this, a clip is brought down to it whole: past 1.0 an MP3 crackles, and
                               # MP3 itself overshoots a few hundredths (at 0.98, Quartz's sample still came back at 1.01)
folder = sys.argv[1]
opts = onnxruntime.SessionOptions()
# its threads sleep while they wait for one another instead of spinning: the same clip for 40-46 seconds of processor
# time in place of 99-110, no slower, on a machine busy with tests (Dec 22)
opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
if len(sys.argv) > 2:          # a thread count: the clips made ahead, on a few of the machine's threads (voice.py)
    opts.intra_op_num_threads, opts.inter_op_num_threads = int(sys.argv[2]), 1
kokoro = Kokoro.from_session(onnxruntime.InferenceSession(f"{folder}/kokoro-v1.0.onnx", opts, providers=resolve_providers()),
                             f"{folder}/voices-v1.0.bin")
added = {}


def style(name):
    """A voice's style: Kokoro's own, or one of the added voices (voice.py fetched it and checked its hash), read as
    the raw little-endian float32 tensor its torch file holds, [510, 1, 256], and never unpickled."""
    try:
        return kokoro.get_voice_style(name)
    except KeyError:
        pass
    if name not in added:
        with zipfile.ZipFile(f"{folder}/added/{name}.pt") as z:
            data = z.read(next(n for n in z.namelist() if n.endswith("/data/0")))
        added[name] = numpy.frombuffer(data, dtype="<f4").reshape(510, 1, 256)
    return added[name]


def sounds(text, lang):
    """The text as espeak writes its sounds in that English (Kokoro set espeak up as it loaded), one reader kept for
    each, before any is left out for Kokoro's: a change may need one Kokoro lacks (Scottish ʉ, read as u)."""
    if lang not in readers:
        from phonemizer.backend import EspeakBackend
        readers[lang] = EspeakBackend(lang, preserve_punctuation=True, with_stress=True)
    return readers[lang].phonemize([text])[0].strip()


readers = {}
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    try:
        ask = json.loads(line)
        voice = ask.get("voice") or "af_heart"
        if ask.get("mix"):                              # a blend, or an added voice: its parts, weighed
            voice = sum(style(name) * share for name, share in ask["mix"]).astype(numpy.float32)
        lang = ask.get("lang") or ("en-gb" if str(ask.get("voice", "")).startswith("b") else "en-us")
        if ask.get("changes") is not None:              # a regional voice: its region's sounds, its changes made
            said = sounds(ask["text"], lang)
            for pattern, put in ask["changes"]:
                said = re.sub(pattern, put, said)
            samples, rate = kokoro.create(said, voice=voice, speed=1.0, is_phonemes=True)
        else:
            samples, rate = kokoro.create(ask["text"], voice=voice, speed=1.0, lang=lang)
        peak = float(numpy.abs(samples).max()) if len(samples) else 0.0
        if peak > PEAK:
            samples = samples * (PEAK / peak)
        # a fifth of a second of quiet first: an iPhone going on to the next clip loses its opening moment, and
        # Kokoro speaks within a few hundredths, so that was the sentence's first word; heard, it is a breath
        samples = numpy.concatenate([numpy.zeros(int(rate * LEAD), dtype=samples.dtype), samples])
        if ask["out"].endswith(".mp3"):                 # a seventh of a WAV's size: quick to reach a phone
            soundfile.write(ask["out"], samples, rate, format="MP3", subtype="MPEG_LAYER_III", compression_level=0.5,
                            bitrate_mode="VARIABLE")
        else:
            soundfile.write(ask["out"], samples, rate)
        print(json.dumps({"out": ask["out"]}), flush=True)
    except Exception as err:                            # one bad line never ends the worker
        print(json.dumps({"error": f"{err.__class__.__name__}: {err}"}), flush=True)

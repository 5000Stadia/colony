"""Kokoro, kept loaded: one JSON line in ({"text", "voice", "out"}), one line out (the WAV written, or an error). Run
by the board with the Python of colony's voice folder, which has kokoro-onnx; it imports nothing of colony's."""
import json
import sys

import numpy
import soundfile
from kokoro_onnx import Kokoro

LEAD = 0.2
folder = sys.argv[1]
if len(sys.argv) > 2:          # a thread count: the clips made ahead, on a few of the machine's threads (voice.py)
    import onnxruntime
    from kokoro_onnx.session import resolve_providers
    opts = onnxruntime.SessionOptions()
    opts.intra_op_num_threads, opts.inter_op_num_threads = int(sys.argv[2]), 1
    kokoro = Kokoro.from_session(onnxruntime.InferenceSession(f"{folder}/kokoro-v1.0.onnx", opts, providers=resolve_providers()),
                                 f"{folder}/voices-v1.0.bin")
else:
    kokoro = Kokoro(f"{folder}/kokoro-v1.0.onnx", f"{folder}/voices-v1.0.bin")
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    try:
        ask = json.loads(line)
        samples, rate = kokoro.create(ask["text"], voice=ask.get("voice") or "af_heart", speed=1.0,
                                      lang="en-gb" if str(ask.get("voice", "")).startswith("b") else "en-us")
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

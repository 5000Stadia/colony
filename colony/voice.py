"""Replies read aloud in a natural voice made on this machine (Kokoro, open weights): nothing leaves it, nothing is
paid for. Optional: `colony voice --setup` installs it in colony's own folder, apart from colony's Python; without it,
Chat reads with the phone's own voice."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import unicodedata

from . import board

MODEL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
# The voices, as the person picks them in Chat (the person, Dec 9): Kokoro's English voices, by accent and voice (Fable
# is shown as Arthur, since Fable is also a model's name); six more made from scratch for Kokoro, from no one's
# recordings, and given to everyone (CC0, github.com/n33kos/kokoro-voices); and a woman and a man of each other
# language Kokoro speaks (French has only a woman), its best graded or first, reading English in their own voice.
GROUPS = (("American, women", (("af_heart", "Heart"), ("af_bella", "Bella"), ("af_nicole", "Nicole"), ("af_aoede", "Aoede"),
                               ("af_kore", "Kore"), ("af_sarah", "Sarah"), ("af_nova", "Nova"), ("af_sky", "Sky"),
                               ("af_alloy", "Alloy"), ("af_jessica", "Jessica"), ("af_river", "River"), ("af_mica", "Mica"),
                               ("af_quartz", "Quartz"), ("af_amber", "Amber"))),
          ("American, men", (("am_michael", "Michael"), ("am_fenrir", "Fenrir"), ("am_puck", "Puck"), ("am_echo", "Echo"),
                             ("am_eric", "Eric"), ("am_liam", "Liam"), ("am_onyx", "Onyx"), ("am_adam", "Adam"),
                             ("am_santa", "Santa"), ("am_granite", "Granite"), ("am_slate", "Slate"), ("am_ash", "Ash"))),
          ("British, women", (("bf_emma", "Emma"), ("bf_isabella", "Isabella"), ("bf_alice", "Alice"), ("bf_lily", "Lily"))),
          ("British, men", (("bm_fable", "Arthur"), ("bm_george", "George"), ("bm_lewis", "Lewis"), ("bm_daniel", "Daniel"))),
          ("Other languages, women", (("jf_alpha", "Alpha (Japanese)"), ("zf_xiaoxiao", "Xiaoxiao (Mandarin)"),
                                      ("ef_dora", "Dora (Spanish)"), ("ff_siwis", "Siwis (French)"), ("hf_alpha", "Alpha (Hindi)"),
                                      ("if_sara", "Sara (Italian)"), ("pf_dora", "Dora (Portuguese)"))),
          ("Other languages, men", (("jm_kumo", "Kumo (Japanese)"), ("zm_yunxi", "Yunxi (Mandarin)"), ("em_alex", "Alex (Spanish)"),
                                    ("hm_omega", "Omega (Hindi)"), ("im_nicola", "Nicola (Italian)"),
                                    ("pm_alex", "Alex (Portuguese)"))))
# Each voice has a blend after it (the person, Dec 9): the voice, another voice of its gender, and any voice, the two
# drawn at random from all there are (Kokoro's 54, other languages too, and the six added), and kept here so a blend
# never changes. SHARES, theirs too: first 40/40/20; heard, too close to the voice it starts from, so 30/45/25. Some
# draws then sounded off at those shares, so each voice had three draws and the person picked the most human by ear
# (note n1042a161): these are their picks, each by its id with (its own name, the voice of its gender, any voice). Four
# voices have a second blend, a draw the person liked as well. The names are the agent's, at the person's ask, one per
# blend and none a voice's, shown alone (the person wants every voice to have one name): "Juniper", not what it's from.
BLENDS = {"af_heart_blend": ("Juniper", "zf_xiaoni", "af_sarah"), "af_bella_blend": ("Lyra", "af_aoede", "bm_daniel"),
          "af_nicole_blend": ("Vivian", "af_amber", "af_heart"), "af_aoede_blend": ("Melody", "af_river", "am_onyx"),
          "af_kore_blend": ("Marisol", "ef_dora", "am_echo"), "af_sarah_blend": ("Hazel", "af_heart", "af_river"),
          "af_nova_blend": ("Stella", "jf_tebukuro", "ff_siwis"), "af_sky_blend": ("Celeste", "af_quartz", "bm_lewis"),
          "af_alloy_blend": ("Sienna", "af_sarah", "em_alex"),
          "af_jessica_blend": ("Harper", "jf_nezumi", "bf_isabella"),
          "af_river_blend": ("Willow", "if_sara", "af_heart"), "af_mica_blend": ("Opal", "af_quartz", "af_nicole"),
          "af_quartz_blend": ("Jade", "af_sarah", "ff_siwis"), "af_amber_blend": ("Aurora", "af_jessica", "af_sky"),
          "am_michael_blend": ("Grant", "hm_omega", "zm_yunxia"), "am_fenrir_blend": ("Ulric", "am_echo", "af_sky"),
          "am_puck_blend": ("Oberon", "pm_santa", "af_aoede"), "am_echo_blend": ("Miles", "bm_george", "bm_daniel"),
          "am_eric_blend": ("Leif", "jm_kumo", "af_jessica"), "am_liam_blend": ("Rowan", "jm_kumo", "pm_santa"),
          "am_onyx_blend": ("Flint", "bm_daniel", "af_kore"), "am_adam_blend": ("Kris", "pm_santa", "jf_gongitsune"),
          "am_santa_blend": ("Noel", "bm_fable", "am_onyx"), "am_granite_blend": ("Cliff", "bm_george", "ef_dora"),
          "am_slate_blend": ("Grey", "am_santa", "bm_lewis"), "am_ash_blend": ("Phoenix", "zm_yunxi", "zm_yunxia"),
          "bf_emma_blend": ("Clara", "af_sky", "pf_dora"), "bf_isabella_blend": ("Rosalind", "af_river", "zm_yunxia"),
          "bf_alice_blend": ("Wren", "af_quartz", "bm_fable"), "bf_lily_blend": ("Iris", "af_jessica", "zm_yunyang"),
          "bm_fable_blend": ("Merlin", "zm_yunxi", "af_sarah"), "bm_george_blend": ("Edmund", "em_santa", "pm_alex"),
          "bm_lewis_blend": ("Carroll", "am_michael", "im_nicola"),
          "bm_daniel_blend": ("Declan", "am_granite", "af_aoede"), "jf_alpha_blend": ("Hana", "hf_beta", "jf_tebukuro"),
          "zf_xiaoxiao_blend": ("Mei", "bf_emma", "pf_dora"), "ef_dora_blend": ("Lucia", "af_jessica", "am_onyx"),
          "ff_siwis_blend": ("Margot", "af_sky", "am_eric"), "hf_alpha_blend": ("Asha", "ff_siwis", "bm_lewis"),
          "if_sara_blend": ("Chiara", "zf_xiaobei", "af_nicole"), "pf_dora_blend": ("Flora", "af_heart", "em_alex"),
          "jm_kumo_blend": ("Sora", "am_santa", "hm_psi"), "zm_yunxi_blend": ("Kai", "am_puck", "pm_alex"),
          "em_alex_blend": ("Mateo", "im_nicola", "zm_yunjian"), "hm_omega_blend": ("Arjun", "jm_kumo", "zm_yunjian"),
          "im_nicola_blend": ("Marco", "zm_yunyang", "af_sky"), "pm_alex_blend": ("Tiago", "zm_yunxi", "am_granite"),
          "am_santa_blend2": ("Klaus", "jm_kumo", "af_jessica"), "zm_yunxi_blend2": ("Ren", "am_onyx", "af_nicole"),
          "em_alex_blend2": ("Diego", "am_onyx", "af_nova"), "pm_alex_blend2": ("Rafael", "em_santa", "af_amber")}
SHARES = (0.30, 0.45, 0.25)
BLEND = "_blend"


def base(voice):
    """The voice a blend starts from: af_heart for af_heart_blend and for a second, af_heart_blend2."""
    return re.sub(BLEND + r"\d*$", "", voice)


# Voices offered only in their blends: Santa alone sounded bad to the person, its blends good (Dec 9).
ONLY_BLENDED = {"am_santa"}
# Regional Englishes (the person, Dec 9: a bunch of regional voices, men and women, as a side project). Kokoro speaks
# only American and British English, so a regional voice is a voice reading the sounds of its region: espeak's own
# regional English where it has one, and where it has none (Australian, Irish, Southern US), its British or American
# with the sounds the accent is known for changed. Each region: (its name in the picker, espeak's code, the changes,
# regular expressions on espeak's phonemes, made in order). Kokoro has no ʉ (Scottish "you"): it is read as u.
_V = "aeiouæɐɑɒɔəɛɜɪʊʌɚɤøœɨ"
_END = r"(?=[\s,.!?;:—…]|$)"
_FLAP = (rf"(?<=[{_V}ː])t(?= ?[{_V}])", "ɾ")                 # t between vowels, as in "better", "get it"
_IN = (rf"(?<![ˈˌ])ɪŋ{_END}", "ɪn")                          # "going" as "goin'"
REGIONS = {
    "scot": ("Scottish", "en-gb-scotland", (("ʉ", "u"),)),
    "irish": ("Irish", "en-us", (("θ", "t"), ("ð", "d"), ("ɾ", "t"), ("eɪ", "eː"), ("oʊ", "oː"), ("aɪ", "ɐɪ"),
                                 ("aʊ", "ɐʊ"), ("ʌ", "ɤ"), ("ɑːɹ", "aːɹ"), ("ɑː", "ɒ"), ("ɔː", "ɒː"), ("ɔ", "ɒ"), _IN)),
    "aus": ("Australian", "en-gb", (("aɪ", "ɔɪ"), ("aʊ", "æɔ"), ("eɪ", "ɐɪ"), ("əʊ", "aʊ"), ("iː", "əi"), ("ɑː", "aː"),
                                    ("ʌ", "ɐ"), ("ɔː", "oː"), ("ɒ", "ɔ"), ("eə", "eː"), (rf"(ˈ\S*?)ə{_END}", r"\1ɐ"),
                                    _FLAP)),
    "nyc": ("New York", "en-us-nyc", ()),
    "south": ("Southern US", "en-us", (("aɪ", "aː"), (r"ɛ(?=[nm])", "ɪ"), ("eɪ", "ɛɪ"), ("oʊ", "əʊ"), ("aʊ", "æʊ"),
                                       ("ˈæ", "ˈæə"), _IN)),
    "carib": ("Caribbean", "en-029", ()),
    "brum": ("Brummie", "en-gb-x-gbcwmd", ()),
    "lancs": ("Lancashire", "en-gb-x-gbclan", ()),
}
# Two women and two men for each region, each by its id with (its own name, the voices it is read in, in equal shares,
# its region): the names the agent's. An accent classifier (CommonAccent) heard the voice more than the sounds: a voice
# kept its own accent whatever it read, and the Scottish sounds moved it toward Scotland most in British voices (Dec 9).
# So the regions of Britain, Ireland and Australia are read in Kokoro's four British women and four British men, alone
# or two together, each once; the American regions in American voices.
REGIONAL = {
    "scot_isla": ("Isla", ("bf_emma",), "scot"), "scot_kirsty": ("Kirsty", ("bf_emma", "bf_lily"), "scot"),
    "scot_callum": ("Callum", ("bm_george",), "scot"), "scot_angus": ("Angus", ("bm_george", "bm_daniel"), "scot"),
    "irish_maeve": ("Maeve", ("bf_isabella", "bf_lily"), "irish"), "irish_orla": ("Orla", ("bf_lily",), "irish"),
    "irish_conor": ("Conor", ("bm_fable", "bm_daniel"), "irish"), "irish_fergal": ("Fergal", ("bm_fable",), "irish"),
    "aus_matilda": ("Matilda", ("bf_emma", "bf_isabella"), "aus"), "aus_brooke": ("Brooke", ("bf_isabella", "bf_alice"), "aus"),
    "aus_lachlan": ("Lachlan", ("bm_george", "bm_lewis"), "aus"), "aus_jarrah": ("Jarrah", ("bm_fable", "bm_lewis"), "aus"),
    "nyc_gina": ("Gina", ("af_kore",), "nyc"), "nyc_roxie": ("Roxie", ("af_sarah",), "nyc"),
    "nyc_frankie": ("Frankie", ("am_puck",), "nyc"), "nyc_benny": ("Benny", ("am_eric",), "nyc"),
    "south_savannah": ("Savannah", ("af_bella",), "south"), "south_lacey": ("Lacey", ("af_aoede",), "south"),
    "south_beau": ("Beau", ("am_fenrir",), "south"), "south_travis": ("Travis", ("am_michael",), "south"),
    "carib_marcia": ("Marcia", ("af_heart",), "carib"), "carib_paulette": ("Paulette", ("af_nova",), "carib"),
    "carib_winston": ("Winston", ("am_onyx",), "carib"), "carib_desmond": ("Desmond", ("am_echo",), "carib"),
    "brum_tracey": ("Tracey", ("bf_isabella",), "brum"), "brum_julie": ("Julie", ("bf_emma", "bf_alice"), "brum"),
    "brum_gary": ("Gary", ("bm_daniel",), "brum"), "brum_kev": ("Kev", ("bm_george", "bm_fable"), "brum"),
    "lancs_elsie": ("Elsie", ("bf_alice",), "lancs"), "lancs_mavis": ("Mavis", ("bf_alice", "bf_lily"), "lancs"),
    "lancs_alf": ("Alf", ("bm_lewis",), "lancs"), "lancs_stan": ("Stan", ("bm_lewis", "bm_daniel"), "lancs"),
}
# Each voice, then its blends, as the picker shows them, then the regional voices: {id: what it is called}.
VOICES = tuple(x for _, vs in GROUPS for v, n in vs
               for x in (() if v in ONLY_BLENDED else ((v, n),))
               + tuple((b, BLENDS[b][0]) for b in BLENDS if base(b) == v)) + tuple(
    (v, n) for v, (n, _, _) in REGIONAL.items())
# The six added voices: fetched from their source at the commit pinned here, and kept only where each file's hash is
# the one here, so what is fetched can never change under colony. The voice reads each as the numbers it holds.
ADDED = "https://raw.githubusercontent.com/n33kos/kokoro-voices/bbf160ee12f887b872d4f7f18ec0c29ce186086c/voices/"
ADDED_SHA = {"af_mica": "3f7ecf859dddcc64e3d04bb4c5d0d99751c991bcd864a3019abbeaf6ba68c6a3",
             "af_quartz": "cf6c844943e5f6a91f44ea5b116b7c00a971c87bfc713a8bbdd1faedf819ea1c",
             "af_amber": "471daa9809de3f45de5076b245db331a7fc87a306fe3400cd3356a67fc5744b2",
             "am_granite": "9d564d9fda369753e96216fe306d132286b05eea342b4378fff6399443ef4544",
             "am_slate": "c3a56146ae166f1754a67873734fe70df71a78803c9fea87e68c055ff6946ffd",
             "am_ash": "7c4c6447d1fb456f91daf4cd9eb788cb1f65d8d38e524862be1ba9e13e4fff2f"}
DEFAULT = "am_echo"          # the voice out of the box; the person's own choice stands after it
# What a voice says when it is chosen, after its name: a sentence that ranges across the sounds of speech (a question,
# an exclamation, numbers, a time), so voices are compared by ear. Each voice's is made once and kept for good, apart
# from the clips kept for a while (samples/, about 64 KB each, 6 MB for them all), so trying voices never waits.
SAMPLE = ("Here's how I sound. The quick brown fox jumps over the lazy dog, and at 3:45 on a breezy Thursday, "
          "would you believe it, the jazz quartet played twelve encores!")
IDLE = 600                 # seconds without a word before Kokoro is let go: its memory back, a moment's start next time
KEEP = 1000                # clips kept, newest first (about 63 KB each): a reply played again, or made ahead, plays at once
_lock, _worker = threading.Lock(), {}
_line, _asks, _serving, _order = threading.Condition(), [], [], itertools.count(1)


def folder():
    return board.cache() / "voice"


def python():
    return folder() / "env" / "bin" / "python"


def ready():
    return python().exists() and all((folder() / f).exists() for f in FILES)


def _setup_lock():
    """The lock a setup holds while it runs, held, or None while another holds it."""
    import fcntl
    folder().mkdir(parents=True, exist_ok=True)
    fh = open(folder() / "setup.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def setting_up():
    import fcntl
    try:
        with (folder() / "setup.lock").open("r") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def start_setup():
    """The setup, begun from Settings in a process of its own (minutes, mostly the download): what it says goes to
    setup.log beside the voice."""
    import sys
    folder().mkdir(parents=True, exist_ok=True)
    with open(folder() / "setup.log", "w") as out:
        subprocess.Popen([sys.executable, "-P", "-m", "colony", "voice", "--setup"], stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, start_new_session=True, cwd=str(board.home()))


def setup_failed():
    """Why the last setup begun from Settings stopped short, in its own last line; '' when none did."""
    if ready() or setting_up():
        return ""
    try:
        lines = [x.strip() for x in (folder() / "setup.log").read_text(errors="replace").splitlines() if x.strip()]
    except OSError:
        return ""
    return lines[-1][:300] if lines else ""


def setup(say=print):
    """Its own Python with kokoro-onnx, and the model (about 340 MB, once; about 500 MB on disk with its Python)."""
    import sys
    import urllib.request
    lock = _setup_lock()
    if not lock:
        say("The voice is already being set up.")
        return
    folder().mkdir(parents=True, exist_ok=True)
    if not python().exists():
        say("Making its own Python environment…")
        subprocess.run([sys.executable, "-m", "venv", str(folder() / "env")], check=True)
    say("Installing kokoro-onnx…")
    subprocess.run([str(python()), "-m", "pip", "install", "-q", "kokoro-onnx", "soundfile"], check=True)
    for name in FILES:
        if not (folder() / name).exists():
            say(f"Downloading {name}…")
            part = folder() / (name + ".part")
            urllib.request.urlretrieve(MODEL + name, part)
            part.rename(folder() / name)
    fetch_added(say)
    say("Ready: Chat reads replies in Kokoro's voice.")


def fetch_added(say=lambda _: None):
    """The six added voices not fetched yet (about 520 KB each), each kept only where its hash is the one pinned; where
    one can't be fetched now, it is tried again as the board next starts, and that voice is silent until then."""
    import urllib.request
    where = folder() / "added"
    for name, sha in ADDED_SHA.items():
        if (where / f"{name}.pt").exists():
            continue
        try:
            with urllib.request.urlopen(ADDED + name + ".pt", timeout=60) as got:
                data = got.read()
        except OSError as x:
            say(f"Couldn't fetch the voice {name}: {x}")
            continue
        if hashlib.sha256(data).hexdigest() != sha:
            say(f"The voice {name} fetched isn't the one pinned: left out.")
            continue
        where.mkdir(parents=True, exist_ok=True)
        (where / f"{name}.part").write_bytes(data)
        (where / f"{name}.part").rename(where / f"{name}.pt")


def mixed(voice):
    """What a voice is made of where it isn't one of Kokoro's own: [[voice, share], ...]; None where it is."""
    if voice in BLENDS:
        _, same, any_ = BLENDS[voice]
        return [list(x) for x in zip((base(voice), same, any_), SHARES)]
    if voice in REGIONAL:
        read_in = REGIONAL[voice][1]
        return [[v, 1 / len(read_in)] for v in read_in] if len(read_in) > 1 else mixed(read_in[0]) or [[read_in[0], 1.0]]
    return [[voice, 1.0]] if voice in ADDED_SHA else None


def region(voice):
    """A regional voice's region as the worker reads it: (espeak's code, its changes); None for the rest."""
    if voice in REGIONAL:
        _, code, changes = REGIONS[REGIONAL[voice][2]]
        return code, [list(c) for c in changes]
    return None


def _line_for(text, voice, out):
    """The worker's line for a clip: the voice, what it is made of, and the English it reads (British for a British
    voice, and for its blend; a regional voice's own, with its sound changes)."""
    line = {"text": text, "voice": voice, "mix": mixed(voice), "lang": "en-gb" if voice.startswith("b") else "en-us",
            "out": out}
    if region(voice):
        line["lang"], line["changes"] = region(voice)
    return line


def sample(voice):
    """A voice's sample: its name, then SAMPLE."""
    return f"{dict(VOICES).get(voice, voice)}. {SAMPLE}"


def make_samples(fetch=False):
    """Every voice's sample, those not made yet, one after another: run in the background as the board starts, for the
    board it started with (its home changed under it, as a test's board ends in the process running the tests, it stops);
    fetch: the added voices fetched first, where they aren't yet."""
    mine = board.home()
    if ready():
        if fetch:
            fetch_added()
        for v, _ in VOICES:
            if board.home() != mine:
                return
            speak(sample(v), v)


def warm():
    """Kokoro loaded and waiting, so the first words come without its start."""
    if ready():
        with _lock:
            _start()


def _start():
    _worker["used"] = time.time()
    w = _worker.get("proc")
    if not w or w.poll() is not None:
        w = subprocess.Popen([str(python()), "-u", str(Path(__file__).with_name("voice_worker.py")), str(folder())],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        _worker["proc"] = w
        json.loads(w.stdout.readline() or "{}")       # loaded
        if not _worker.get("watch"):
            _worker["watch"] = threading.Thread(target=_let_go, daemon=True)
            _worker["watch"].start()
    return w


def _let_go():
    """Kokoro holds about 800 MB while loaded: after IDLE seconds unasked, it is stopped, and the next ask starts it."""
    while True:
        time.sleep(30)
        with _lock:
            w = _worker.get("proc")
            if w and w.poll() is None and time.time() - _worker.get("used", 0) > IDLE:
                w.terminate()
                try:
                    w.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    w.kill()
                _worker["proc"] = None


def speaks(v):
    """A voice that can be heard here now: every one but an added voice not fetched yet, alone or in a blend."""
    parts = [x for x, _ in (mixed(v) or [[v, 1.0]])]
    return all(x not in ADDED_SHA or (folder() / "added" / f"{x}.pt").exists() for x in parts)


def pick(taken=()):
    """A voice at random for a new project (the person, Dec 10: its first voice random, theirs to change), one no
    other project reads in while one is left, so each new project is told apart by ear."""
    import random
    every = [v for v, _ in VOICES if speaks(v)] or [DEFAULT]
    return random.choice([v for v in every if v not in set(taken)] or every)


def options(chosen=None):
    """The voices as a picker's options, grouped by accent and voice, each followed by its blends; the regional voices
    after the British, a group for each region."""
    from html import escape
    regional = tuple((name, tuple((v, n) for v, (n, _, r) in REGIONAL.items() if r == key))
                     for key, (name, _, _) in REGIONS.items())
    return "".join(f"<optgroup label='{escape(label)}'>" + "".join(
        f"<option value='{v}'{' selected' if v == chosen else ''}>{escape(n)}</option>"
        for v, n in VOICES if base(v) in dict(vs)) + "</optgroup>" for label, vs in GROUPS[:4] + regional + GROUPS[4:])


def _ask(line):
    w = _start()
    w.stdin.write(json.dumps(line) + "\n")
    w.stdin.flush()
    return json.loads(w.stdout.readline() or '{"error": "the voice stopped"}')

# Written forms the voice reads as written ("$100" as "dollar one hundred", "4h" as "four aitch", 🎉 as "party popper"),
# put as said. espeak reads plain numbers, ordinals, % and & well, so those are left to it; Kokoro's own pronouncer
# (misaki) gets money right but runs "10-20" together and spells README, so it is not used.
MONTHS = "January February March April May June July August September October November December".split()
MON = {m[:3].lower(): m for m in MONTHS} | {"sept": "September"}
UNITS = {"ms": "milliseconds", "kb": "kilobytes", "mb": "megabytes", "gb": "gigabytes", "tb": "terabytes",
         "kg": "kilograms", "km": "kilometers", "cm": "centimeters", "mph": "miles per hour"}
SPANS = {"d": "day", "h": "hour", "hr": "hour", "hrs": "hour", "m": "minute", "min": "minute", "mins": "minute",
         "s": "second", "sec": "second", "secs": "second"}
SCALES = {"k": "thousand", "m": "million", "mn": "million", "b": "billion", "bn": "billion", "t": "trillion"}
CASH = {"$": ("dollar", "cent"), "£": ("pound", "pence"), "€": ("euro", "cent")}
SAID = ((r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"), (r"\bvs\.?(?=\s)", "versus"), (r"\bw/(?=\s)", "with"),
        (r"\s*(?:->|→|=>)\s*", " to "), (r"~(?=\d)", "about "), (r"#(?=\d)", "number "), (r"\b24/7\b", "twenty four seven"))


def _day(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _date(y, m, d):
    return f"{MONTHS[int(m) - 1]} {_day(d)}, {y}" if 1 <= int(m) <= 12 and 1 <= int(d) <= 31 else None


def _cash(sign, whole, cents):
    one, small = CASH[sign]
    n, c = int(whole.replace(",", "")), int(cents or 0)
    smalls = f"{c} {small if small == 'pence' or c == 1 else small + 's'}"
    if not n and c:
        return smalls
    return f"{whole} {one}{'' if n == 1 else 's'}" + (f" and {smalls}" if c else "")


def _number(m):
    parts = m.group(0).split(".")
    return f"{parts[0]} point {' '.join(parts[1])}" if len(parts) == 2 else " point ".join(parts)


def spoken(text):
    """The text as it is said aloud: money, dates, times, units and symbols in words, emoji left out."""
    for pat, said in SAID:
        text = re.sub(pat, said, text, flags=re.I)
    text = re.sub(r"https?://(?:www\.)?([\w-]+(?:\.[\w-]+)+)\S*?(?=[.,;:!?)]*(?:\s|$))", r"\1", text)
    # money: a range, an amount with its scale ($2.5M), then dollars and cents
    text = re.sub(r"([$£€])(\d[\d,]*(?:\.\d+)?)\s?[-–]\s?\1?(\d[\d,]*(?:\.\d+)?)\b(?![.,]?\d)",
                  lambda m: f"{m.group(2)} to {m.group(3)} {CASH[m.group(1)][0]}s", text)
    text = re.sub(r"([$£€])(\d[\d,]*(?:\.\d+)?)\s?(k|m|mn|b|bn|t|thousand|million|billion|trillion)\b",
                  lambda m: f"{m.group(2)} {SCALES.get(m.group(3).lower(), m.group(3).lower())} {CASH[m.group(1)][0]}s",
                  text, flags=re.I)
    text = re.sub(r"([$£€])(\d[\d,]*)(?:\.(\d\d))?\b", lambda m: _cash(*m.groups()), text)
    text = re.sub(r"(\d)\s?¢", r"\1 cents", text)
    # dates and times
    text = re.sub(r"\b(\d{4})-(\d\d)-(\d\d)\b", lambda m: _date(*m.groups()) or m.group(0), text)
    text = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", lambda m: _date(m.group(3), m.group(1), m.group(2)) or m.group(0), text)
    text = re.sub(r"\b(jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?\s(\d{1,2})\b(?!:)",
                  lambda m: f"{MON[m.group(1).lower()]} {_day(m.group(2))}", text, flags=re.I)
    text = re.sub(r"\b(\d{1,2}):(\d\d)\b(?!:)", lambda m: m.group(1) + (
        "" if m.group(2) == "00" and re.match(r"\s?[ap]\.?m\b", text[m.end():], re.I) else " o'clock" if m.group(2) == "00"
        else f" oh {m.group(2)[1]}" if m.group(2)[0] == "0" else f" {m.group(2)}"), text)
    text = re.sub(r"\b([ap])\.m\.", lambda m: m.group(1).upper() + "M", text, flags=re.I)
    # amounts: 3x, 10-20, 4/5, per month, durations (4h 12m), units (16GB), degrees
    text = re.sub(r"\b(\d+(?:\.\d+)?)x\b", r"\1 times", text)
    text = re.sub(r"(?<![\d.-])(\d+(?:\.\d+)?)\s?[-–]\s?(\d+(?:\.\d+)?)(?![\d-])", r"\1 to \2", text)
    text = re.sub(r"\b(\d+)/(\d+)\b", r"\1 out of \2", text)
    text = re.sub(r"(?<=\w)\s?/\s?(month|mo|year|yr|week|wk|day|hour|hr)\b", lambda m: " per " + {
        "mo": "month", "yr": "year", "wk": "week", "hr": "hour"}.get(m.group(1), m.group(1)), text)
    text = re.sub(r"(?<!the )(?<!')\b(\d+)(?:\s?(ms|hrs|hr|mins|min|secs|sec)|(h|m|s|d))\b", lambda m: (
        f"{m.group(1)} {UNITS['ms']}" if m.group(2) == "ms"
        else f"{m.group(1)} {SPANS[m.group(2) or m.group(3)]}{'' if m.group(1) == '1' else 's'}"), text)
    text = re.sub(r"\b(\d+(?:\.\d+)?)\s?(kb|mb|gb|tb|kg|km|cm|mph)\b", lambda m: f"{m.group(1)} {UNITS[m.group(2).lower()]}",
                  text, flags=re.I)
    text = re.sub(r"°\s?([FC])\b", lambda m: " degrees " + ("Fahrenheit" if m.group(1) == "F" else "Celsius"), text)
    text = text.replace("°", " degrees")
    # decimals and versions: a point said, not a full stop's pause (3.14 is three point one four; 2.1.3 two point one point three)
    text = re.sub(r"(?<![\d.])\d+(?:\.\d+)+(?![\d.]*\d)", _number, text)
    # a name with a dot in it (board.py, example.com) is said with the dot
    text = re.sub(r"\b([A-Za-z][\w-]*)\.([a-z]{2,4})\b", r"\1 dot \2", text)
    # emoji and pictographs are seen, not said
    text = "".join(c for c in text if unicodedata.category(c) != "So" and c not in "‍️")
    return re.sub(r" ([.,!?;:])", r"\1", re.sub(r"[ \t]+", " ", text)).strip()


def _turn(out, ahead, gone):
    """Wait for the voice, which makes one clip at a time. The clip being listened to comes before one made ahead of
    the listening; of those listened to, the newest ask first, since that is what the person went on to; those made
    ahead, in the order asked. An asker who has left (they skipped on, or closed the page) gives up its place, so
    nothing is made for a clip no one waits for. True: the voice is this ask's, to give back with _free. False: the
    clip was made meanwhile. None: the asker left."""
    n = next(_order)
    me = (1, n) if ahead else (0, -n)
    with _line:
        _asks.append(me)
        try:
            while True:
                if out.exists():
                    return False
                if gone and gone():
                    return None
                if not _serving and min(_asks) == me:
                    _serving.append(me)
                    return True
                _line.wait(0.1 if gone else 1)
        finally:
            _asks.remove(me)
            _line.notify_all()


def _free():
    with _line:
        _serving.clear()
        _line.notify_all()


def _where(text, voice):
    """(the voice, the words as said, the file their clip is kept in); no file where there is nothing to say."""
    voice = voice if voice in dict(VOICES) else DEFAULT
    text = spoken(" ".join(text.split()))[:1200]
    if not text:
        return voice, text, None
    kept = folder() / "samples" if text == spoken(" ".join(sample(voice).split()))[:1200] else folder() / "cache"
    kept.mkdir(parents=True, exist_ok=True)
    # what a blend or an added voice is made of is part of its clip's name: its shares changed, its clips are made anew;
    # so is a regional voice's region, with its sound changes
    made = (f"{voice}\n{text}\nlead\n" + (json.dumps(mixed(voice)) if mixed(voice) else "")
            + (json.dumps(region(voice), ensure_ascii=False) if region(voice) else ""))
    return voice, text, kept / (hashlib.sha1(made.encode()).hexdigest() + ".mp3")


def speak(text, voice=None, ahead=False, gone=None):
    """An MP3 of the text in the voice: kept, so the same words again come at once. None where it can't be made, or
    where the asker left before its turn (gone, a check the asker gives; ahead: made ahead of the listening)."""
    if not ready():
        return None
    voice, text, out = _where(text, voice)
    if not out:
        return None
    if out.exists():
        return out
    mine = _turn(out, ahead, gone)
    if mine is None:
        return None
    if mine:
        try:
            with _lock:                                  # one at a time: the worker reads one line, answers one
                if not out.exists():
                    # written beside it and moved into place whole: an ask for the same clip waiting its turn takes
                    # the file the moment it is there, and took it half-written, so the clip stopped short and the
                    # reading went on to the next (2026-11-10: six pairs of asks in six, at speeds that catch the voice up)
                    part = out.with_name("making-" + out.name)
                    got = _ask(_line_for(text, voice, str(part)))
                    if got.get("error"):
                        part.unlink(missing_ok=True)
                        return None
                    os.replace(part, out)
        finally:
            _free()
    _trim()
    return out if out.exists() else None


def _trim():
    """The cache kept to its newest KEEP clips."""
    cache = folder() / "cache"
    def made(f):                                         # another ask may have trimmed it a moment ago
        try:
            return f.stat().st_mtime
        except OSError:
            return 0
    old = list(cache.glob("*.wav")) + sorted(cache.glob("*.mp3"), key=made)[:-KEEP]
    for f in old:
        f.unlink(missing_ok=True)


# ---------------------------------------------------------------- clips made ahead (the person's ask, Dec 9)
# With "voice_ahead" on (Settings → Make clips ahead; off by default, so a machine whose person doesn't listen spends
# nothing on it), the newest AHEAD replies waiting in Chat's line have their clips made before they are played, so
# playing them starts at once. It runs in a voice of its own, at the lowest priority and on THREADS of the machine's
# threads, so a clip the person asks for is never held up behind one made ahead; and only while the machine is less
# than BUSY in use, looked at before each clip.
AHEAD = 30                 # replies, the newest waiting in the line
BUSY = 0.70                # the share of the machine in use from which nothing is made ahead
THREADS = 4
LOOK = 60                  # seconds between looks at the line
_spare = {}

# Chat's player splits a reply's part into clips (board.py: chunks, sectionsOf, piecesOf), and a clip made ahead is of
# use only if it is the very one the player will ask for: these follow it step for step, lengths counted as a page
# counts them (UTF-16) and spaces as its \s and trim() take them. tests/test_board.py holds the two to the same clips.
_WS = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_S = f"[{_WS}]"
_SENT = re.compile(r"[^\n\r\u2028\u2029]+?(?:" + "".join(f"(?<!(?<![A-Za-z0-9_]){a})" for a in (
    r"e\.g", r"i\.e", "vs", "Dr", "Mr", "Mrs", "Ms", "St", "[A-Z]")) + rf"[.!?]+(?={_S}|\Z)|\Z)")
SECTION, HEADING = 600, 80


def _n(s):
    return len(s.encode("utf-16-le")) // 2


def _bare(s):
    return re.sub(f"^{_S}+|{_S}+$", "", s)


def _sentences(p):
    return [x for x in map(_bare, _SENT.findall(p) or [p]) if x]


def _chunks(text):
    """chunks(): a quick start of two sentences, then each clip as long as all that has played lets it be made in time."""
    out, want, heard, made, lead, said = [], 80, 0, 0, "", 0
    def push(c):
        nonlocal want, heard, made
        if out:
            made += _n(c)
        out.append(c)
        heard += _n(c)
        want = min(600, max(40, heard / 0.85 - made))
    for p in re.split(f"\n{_S}*\n", text):
        p = _bare(re.sub(f"{_S}+", " ", p))
        if not p:
            continue
        cur = ""
        for x in _sentences(p):
            if not out:
                lead, said = f"{lead} {x}" if lead else x, said + 1
                if said >= 2 and len(lead.split(" ")) >= 4:
                    push(lead)
                continue
            if cur and _n(cur + " " + x) > want:
                push(cur)
                cur = ""
            cur = f"{cur} {x}" if cur else x
        if cur:
            push(cur)
    if not out and lead:
        push(lead)
    return out


def _sections(text):
    """sectionsOf(): a long part in sections of about SECTION, each to start with a short clip."""
    if _n(text) <= SECTION:
        return [text]
    out, cur = [], ""
    for p in filter(None, map(_bare, re.split(f"\n{_S}*\n", text))):
        cut = [p]
        if _n(p) > SECTION:
            cut = []
            for x in _sentences(re.sub(f"{_S}+", " ", p)):
                if cut and _n(cut[-1] + " " + x) <= SECTION:
                    cut[-1] += " " + x
                else:
                    cut.append(x)
        for q in cut:
            if _n(cur) >= HEADING:
                out.append(cur)
                cur = ""
            cur = f"{cur}\n\n{q}" if cur else q
    if cur:
        out.append(cur)
    return out


def pieces(text):
    """A part's clips, as Chat's player asks for them."""
    return [c for s in _sections(text) for c in _chunks(s) if _bare(c)]


def wanted(plist, n=AHEAD):
    """The clips of the newest n replies in the line, in the order Play reads them: each one's project named, in its
    voice, then its parts."""
    got = board.line(plist)
    out = []
    for x in got["line"][-n:]:
        info = got["projects"].get(x["p"]) or {}
        v = info.get("voice")
        if info.get("name"):
            out.append((info["name"] + ".", v))
        for b in board.line_text(plist[int(x["p"])], [k for k, _ in x["b"]]):
            out += [(c, v) for c in pieces(b["text"])]
    return out


def in_use(gap=3.0):
    """The share of the machine in use over the next gap seconds, from /proc/stat (0 where it can't be read)."""
    def look():
        f = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
        return sum(f), f[3] + (f[4] if len(f) > 4 else 0)
    try:
        t0, i0 = look()
        time.sleep(gap)
        t1, i1 = look()
    except (OSError, ValueError, IndexError):
        return 0.0
    return 1 - (i1 - i0) / (t1 - t0) if t1 > t0 else 0.0


def ahead_on(reg=None):
    s = (reg or board.registry())["settings"]
    return bool(s.get("voice_ahead")) and s.get("read_aloud", True) is not False and ready()


def _spare_ask(line):
    w = _spare.get("proc")
    if not w or w.poll() is not None:
        nice = ["nice", "-n", "19"] if Path("/usr/bin/nice").exists() or Path("/bin/nice").exists() else []
        w = subprocess.Popen(nice + [str(python()), "-u", str(Path(__file__).with_name("voice_worker.py")), str(folder()),
                                     str(THREADS)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
        _spare["proc"] = w
        json.loads(w.stdout.readline() or "{}")
    w.stdin.write(json.dumps(line) + "\n")
    w.stdin.flush()
    return json.loads(w.stdout.readline() or '{"error": "the voice stopped"}')


def _spare_go():
    w = _spare.pop("proc", None)
    if w and w.poll() is None:
        w.terminate()
        try:
            w.wait(timeout=5)
        except subprocess.TimeoutExpired:
            w.kill()


def make_ahead(plist, still=lambda: True, busy=in_use):
    """One pass: each wanted clip not made yet, while still() holds and the machine is less than BUSY in use. How
    many were made."""
    n = 0
    try:
        for piece, v in wanted(plist):
            v, text, out = _where(piece, v)
            if not out or out.exists():
                continue
            if not still() or busy() >= BUSY:
                break
            part = out.with_name("ahead-" + out.name)
            if _spare_ask(_line_for(text, v, str(part))).get("error"):
                part.unlink(missing_ok=True)
                continue
            os.replace(part, out)
            n += 1
    finally:
        _spare_go()                                      # its memory back (about 800 MB) until the next look
        if n:
            _trim()
    return n


def ahead_keep(every=LOOK):
    """The look, every few seconds, for clips to make ahead; for the board it was started for, as make_samples."""
    mine = board.home()
    while board.home() == mine:
        try:
            if ahead_on():
                make_ahead(board.projects(board.registry()), still=lambda: board.home() == mine and ahead_on())
        except Exception as x:
            board.line_trouble(f"a pass making clips ahead failed: {x.__class__.__name__}: {x}")
        time.sleep(every)


def heard(ask, agent, made):
    """The last few asks for a clip, to see what a phone asks for: when, which bytes, whether it was made."""
    log = folder() / "asks.log"
    try:
        lines = log.read_text().splitlines()[-40:] if log.exists() else []
        lines.append(f"{board.now()} range={ask or '-'} made={made} {agent[:80]}")
        log.write_text("\n".join(lines) + "\n")
    except OSError:
        pass

"""Who runs a project's agent. Each program colony can run (Claude Code, Codex) is a Provider: how to start its CLI in
tmux, how to wire a project so the agent knows the colony and gets its notes and mail, and how to read its screen and
records. Provider below is the one place this is written down: each shape colony asks of a program is a member there,
saying what it is, with what colony does when a program doesn't supply it. A program joins by subclassing it, filling
in the required members (REQUIRED) and what it does its own way, and adding an entry to PROVIDERS; the board, settings
and forms offer it from then on, and `colony doctor` lists each shape as its own, colony's default, or missing.

Code outside this file asks a program for a shape by calling it, never by checking which program it is or whether it
has the member; what only one program can do is marked with a `PROVIDER:` comment where it is used. The colony's own
mechanisms (notes, gates, mail, the roadmap, the watcher) are provider-agnostic: files in .board/, the `colony`
command, and text typed into a tmux session. Keep new ones that way.
"""
import json
import os
import re
import sys
import shlex
from pathlib import Path

from .jsonl import read_line

# What every tier helper is told, on either program (R205): a notes file a compaction or a fresh round can lean on,
# and waiting that re-reads the conversation once, not at every check.
CHILD_CLEANUP = ("Stop only your own test processes using saved handles or verified PIDs. Never clean up by "
                 "matching program names or command lines.")
HELPER_BODY = ("Do the task you are given within its brief, and hand in what you find and do. Keep a short notes file "
               "for the task as you go, in a scratch folder you make for it outside what you commit, and name it in your "
               "report; delete only what you made. Write down what you found, what you decided and why, and the "
               "exact commands that check the work with their last results; a review writes each finding there as it "
               "finds it. Wait on a long run with one command that blocks until it ends, not by checking it again and "
               "again. " + CHILD_CLEANUP)


def helper_body(root, tier):
    """HELPER_BODY for a tier, where its tier shares an item's running notes (R206): their folder, by its full path,
    for a helper whose brief can't be given its notes line (Codex's) and one in a worktree."""
    from . import worknotes
    if tier not in worknotes.NOTED:
        return HELPER_BODY
    return ("Do the task you are given within its brief, and hand in what you find and do. Where it serves a roadmap "
            "item, that item's running notes, shared by everyone who works on it, are "
            f"{worknotes.folder(Path(root).resolve())}/R#.md (your brief may name the file; their head says what goes "
            "in; colony starts them, else start them yourself): read them before you start, keep them as you go, and "
            "name them in your report. Make a scratch folder of your own outside what you commit, and delete only "
            "what you made. Without running notes, keep a short notes file for the task there and name it in your report: what "
            "you found, what you decided and why, and the exact "
            "commands that check the work with their last results. A review writes each finding as it finds it. "
            "Wait on a long run with one command that blocks until it ends, not by checking it again and again. "
            + CHILD_CLEANUP)

SOURCE = Path(__file__).resolve().parent.parent     # colony's own source folder, wherever it is now


def _signin_environment():
    """A browser login chooses native account credentials, rather than an inherited API/token override."""
    env = dict(os.environ)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_API_KEY",
                 "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_SCOPES",
                 "OPENAI_API_KEY", "OPENAI_ACCESS_TOKEN", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        env.pop(name, None)
    return env


def _signin_url(text, endpoints):
    """Only the native provider's authorization endpoint can become a link; never terminal escape codes or userinfo."""
    from urllib.parse import urlsplit
    plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    for value in re.findall(r"(?<![A-Za-z0-9_:/.-])https://[^\s<>\"']+", plain):
        try:
            url = urlsplit(value)
            if (url.hostname, url.path) in endpoints and url.scheme == "https" and not url.username and \
                    not url.password and url.port in (None, 443) and not url.fragment and "\\" not in value:
                return value
        except ValueError:
            pass
    return None


def signin_eligible(key_, provider):
    """Only an installed program that is enabled or still serves a project needs account checks."""
    if not installed(provider):
        return False
    if enabled(provider):
        return True
    from . import board
    return any(root.exists() and of(root) is provider for root in board.projects())


def _newest_first(path, most=1 << 22, block=1 << 16):
    """A file's lines from its end backwards, at most `most` bytes back: a look back that stops early reads little
    of a transcript that has grown large."""
    with open(path, "rb") as fh:
        pos, rest = fh.seek(0, 2), b""
        while pos > 0 and most > 0:
            step = min(block, pos, most)
            pos, most = pos - step, most - step
            fh.seek(pos)
            lines = (fh.read(step) + rest).split(b"\n")
            rest = lines.pop(0)                  # it may start mid-line: read again with the block before it
            yield from (line for line in reversed(lines) if line.strip())
        if pos == 0 and rest.strip():
            yield rest


def _turn_marks(path, start, started):
    """A Codex rollout read from `start` (a line cut there skipped) to its last whole line: (where that ends, when
    its open turn started or None, whether any turn's start or end was read)."""
    seen = False
    with open(path, "rb") as f:
        f.seek(max(0, start - 1))
        if start and f.read(1) != b"\n":                # begun mid-line: from the next one
            start += len(f.readline())
        at = start
        for line in f:
            if not line.endswith(b"\n"):
                break
            at += len(line)
            if b'"event_msg"' in line and (b'"task_started"' in line or b'"task_complete"' in line or b'"turn_aborted"' in line):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                kind = (e.get("payload") or {}).get("type")
                if kind == "task_started":
                    started, seen = _stamp(e), True
                elif kind in ("task_complete", "turn_aborted"):
                    started, seen = None, True
    return at, started, seen


def _stamp(entry):
    """A transcript entry's time, as a timestamp (0 without one)."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(entry.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _mail_diagnostic(text, prompt, error, assistant, stopped):
    """The last output row before the current input, never the input or an earlier successful reply."""
    lines = re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines()
    inputs = [i for i, line in enumerate(lines) if re.match(prompt, line)]
    if inputs:
        lines = lines[:inputs[-1]]
    elif not stopped:
        return None
    rows = [(i, line) for i, line in enumerate(lines)
            if line.strip() and not re.match(r"^\s*[─━]{4,}", line)]
    if not rows:
        return None
    at, line = rows[-1]
    found = re.fullmatch(error, line)
    if not found:
        return None
    # An assistant's quoted example or tool output is not the program's own diagnostic. A later input starts
    # another turn; within a reply, conservatively leave the reason unknown rather than guessing from its prose.
    last_input = max((i for i, line in enumerate(lines[:at]) if re.match(prompt, line)), default=-1)
    if any(re.match(assistant, line) or line.lstrip().startswith("```") for line in lines[last_input + 1:at]):
        return None
    return found.group("error")


def _mail_reason(provider, diagnostic):
    """A known cause without any provider error body, which may contain tokens, URLs or project material."""
    if diagnostic is None:
        return None
    body = re.sub(r"^(?:API Error:|Error:)\s*", "", diagnostic, flags=re.I)
    http = re.match(r"(?:(?:unexpected status|HTTP(?: status)?)[ :]+)?([45]\d\d)\b", body, re.I)
    status = int(http[1]) if http else None
    if status == 401:
        code, why = 'authentication', 'authentication failed (HTTP 401)'
    elif status == 403:
        code, why = 'authorization', 'access refused (HTTP 403)'
    elif status == 429:
        code, why = 'usage-limit', 'request rate limit reached (HTTP 429)'
    elif status and 500 <= status <= 599:
        code, why = 'server-error', f'provider request failed (HTTP {status})'
    elif re.match(r"(?:Invalid (?:authentication |API )?(?:token|key|credentials)|authentication failed|not logged in|"
                  r"Login expired|(?:Your )?OAuth (?:token|credentials?) (?:has |have )?(?:expired|been revoked)|"
                  r"(?:Your )?refresh token (?:has |was )?(?:expired|revoked|already been used))\b", body, re.I):
        code, why = 'authentication', 'authentication failed'
    elif hit := re.match(r"You've hit your (?:(session|usage|weekly|monthly spend|rate) )?limit\b", body):
        code, why = 'usage-limit', (hit[1] + ' ' if hit[1] else 'usage ') + 'limit reached'
    elif provider.NETWORK.match(body):
        code, why = 'network', 'provider connection failed'
    else:
        return None
    return {'code': code, 'reason': f'{provider.label} {why}.'}


PROBE_WAIT = 60             # seconds a fresh install's one-line probe of a program may take (R125)
TURN_WAIT = 2.0             # seconds an end-of-turn hook reads the transcript again while the turn shows no words yet


def turn_prose(provider, path, wait=0):
    """A turn's prose from its program's transcript (Provider.events): what the agent said since the last message into
    it, read again for up to `wait` seconds while there is none yet, since a program can still be writing it as its
    end-of-turn hook runs."""
    import time
    until = time.time() + wait
    while True:
        there = bool(path) and Path(path).exists()
        evs = provider.events(path) if there else []
        start = max((i for i, (kind, _, _) in enumerate(evs) if kind in ("you", "colony", "compact")), default=-1)
        said = [text for kind, text, _ in evs[start + 1:] if kind == "say"]
        if said or not there or time.time() >= until:
            return "\n\n".join(said)
        time.sleep(0.2)


def _keep(path, text):
    """A file colony writes, rewritten only when it differs and removed when there is nothing to write: what changed."""
    if not text:
        if path.exists():
            path.unlink()
            return [path]
        return []
    if path.exists() and path.read_text() == text:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return [path]


def _block(have, headings):
    """Where colony's section sits in an instructions file: from its heading, or an old one, as a whole line ("## The
    board is yours to keep healthy", another file's section, is not "## The board", and was cut out at every start
    when it was taken for it), to the next section or the end. None when it isn't there."""
    found = [re.search(rf"(?m)^{re.escape(m)}[ \t]*$", have) for m in headings]
    marker = next((f for f in found if f), None)
    if not marker:
        return None
    end = have.find("\n## ", marker.start() + 5)
    return marker.start(), (end + 1 if end != -1 else len(have))


COLONY_HEADINGS = ("## This project is part of a colony", "## The board")


def without_colony(text):
    """An instructions file's text with colony's section taken out: what is the project's own."""
    span = _block(text, COLONY_HEADINGS)
    return text[:span[0]] + text[span[1]:] if span else text


def _place(path, block, headings):
    """Colony's section in an instructions file: an older one brought up to date in place, else added at the end."""
    have = path.read_text() if path.exists() else ""
    span = _block(have, headings)
    if span:
        return _keep(path, have[:span[0]] + block + have[span[1]:])
    return _keep(path, have + ("\n" if have and not have.endswith("\n") else "") + block)


def _cut(path, headings):
    """Colony's section taken out of an instructions file, the rest left as it was: for a private project, whose
    tracked file must not carry it. A file that held nothing else goes."""
    have = path.read_text() if path.exists() else ""
    span = _block(have, headings)
    return _keep(path, have[:span[0]] + have[span[1]:]) if span else []


class Provider:
    """What colony asks of a program, each shape with what stands when the program doesn't supply it."""
    # --- what it is: shown in the forms and settings, and checked installed before it's offered (all required)
    program = site = label = instructions = None   # its command, where to get it, its name, the file it reads a
    #                                                 project's instructions from (two sharing a folder differ)
    accent = None                      # its maker's brand colour, for the bar of its week where Turbo and Throttle show
    models, efforts = (), ()           # suggestions, any value can be typed: models as (id, name) pairs
    # What it can plainly do here that another program can't (R370): need: (what it does, how that was checked, and when).
    # Only what a live check showed; better by degree is the model cards' to say. Checked again as each new model joins.
    can = {}
    aliases, efforts_for = {}, {}      # names it takes for models; the efforts a model takes, where they differ
    reports_cost = True                # whether consult() reports dollars, not only tokens
    reset_restarts_week = True         # a manual refill also starts a new weekly window
    console_env = {}                   # environment a console of this program starts with (PROVIDER:)
    # Waiting costs nothing (colony/waiting.py): a check before each shell command, keyed by event, as (matcher,
    # command); the tool names that run a shell command, the field saying it already runs in the background, what
    # the agent is told instead of sleeping, and whether its hooks answer in JSON even when they let a call through.
    tool_hooks, SHELL_TOOLS, SHELL_BACKGROUND, WAIT_FREE, HOOK_NEEDS_JSON = {}, (), None, "", False
    # Whether a line typed into its console mid-turn reaches the agent at its next step, its prompt hook handing over
    # the mail with it: then mail goes in at once to an agent that waits on it (waiting.py, monitor.py; R237).
    MAIL_MIDTURN = False
    # How much of a hook's text the program hands its agent whole (None: not known); past it, less. Every hook text
    # colony hands is kept within context.OUTPUT_BUDGET, under this (a fact in FACTS, read each night: R238).
    hook_shown = None

    def command(self, label, s, resume=None, root=None):
        """The shell command that starts its interactive agent in tmux with the settings in `s`: provider, model,
        effort, permissions (ask|edits|all|plan) and remote (on|off). Each maps to the CLI's own flags; one it has no
        equivalent for is ignored. Required."""
        raise NotImplementedError

    def stop_console_host(self, root):
        """End a detached host when the person explicitly stops its console."""
        pass

    def hibernate(self, root):
        """Before an idle console sleeps (colony/hibernate.py, R142), let go of what the program keeps for it beyond
        the console itself; False to keep it awake (that won't stop now). Its console resumes the conversation colony
        remembers for it (command(resume=)) when it wakes."""
        return True

    def gather(self, root, dest):
        """Put history in dest, leaving pointers the program follows. Caller stops its writers first."""
        raise NotImplementedError

    def repoint_history(self, old, new):
        """Return (path replacements, report lines) after moving this program's history."""
        return [], []

    def verify_history(self, root):
        """Whether the program can find the bookmarked conversation at its current working folder."""
        return False

    # --- a project's history by section (history.py, R171)
    def transcripts(self, root):
        """The files of a project's own conversations with this program, oldest first."""
        return []

    def metered_turns(self, path, effort=None, model=None):
        """Finished turns in newest-first order: (end timestamp, identity, tokens by model and effort)."""
        yield from ()

    def finished_turn_start(self, payload):
        """When the turn ending at this hook began (0 without timing)."""
        return 0

    def kept(self, roots):
        """What this program keeps on disk for each project's conversations, {root: [files or folders]} (R209)."""
        return {r: self.transcripts(r) for r in roots}

    def scratch(self, roots):
        """The folders this program keeps each project's scratch in, {root: [folders]}, each folder's entries for the
        daily check to sweep (maintenance.py, R210): none unless the program says."""
        return {}

    def scratch_container(self):
        """A shared temp folder the sweep must leave in place and reach through scratch() instead."""
        return None

    def live_scratch(self, root):
        """The names of entries in its scratch folders that are the project's current conversation's (the one its
        console runs or would resume): never due, however long untouched (R210; a project reuses its drafts there)."""
        return set()

    forgets_after = None                # how long the program keeps a conversation after its last use; None: always
    cache_life = None                   # how long its prompt cache keeps a quiet lead's conversation, where that is
    #                                     known and fixed: a conversation quiet nearly that long is refreshed while
    #                                     the cache still holds it (context.py, R193); None: never for quiet

    def conversation_file(self, path):
        """Whether a transcript file is a conversation of the folder's agent, not a one-shot run or a helper's."""
        return True

    def history_events(self, record):
        """What one transcript record says, for the history: [(kind, text)], kind one of "message" (to the agent),
        "reply" (the agent's words), "ran" (a command or edit, one line), "boundary" (the program compacted here)
        and "summary" (what it kept at a compaction)."""
        return []

    def first_run(self, folders):
        """For a migration: the program's own answers to its first-run screens and its trust in these folders (and
        those under them), never a sign-in, key or anything else, or None where it keeps none apart from its config."""
        return None

    def restore_first_run(self, state):
        """Merge first_run's answers into this machine's, keeping every answer already here; returns a line to say,
        or None."""
        return None

    def wire(self, root, protocol, private=False):
        """Put the colony protocol where the CLI reads project instructions, and arrange for `colony notes --deliver`
        output to reach the agent at session start (`--session`) and before each turn typed to it. Rewritten when it
        differs, at tracking, at board start and daily (board.deploy). Private (colony track --private), all of it
        goes in files of the CLI's that the project's history need never see, named in private_files. Required."""
        raise NotImplementedError

    def wired(self, root, private=False):
        """Whether wire() has been done (the doctor asks). Required."""
        raise NotImplementedError

    def strip_instructions(self, root):
        """Remove colony's project instructions when this provider no longer runs a console in the folder."""

    # What wire(private=True) and write_helpers put in a project, as patterns for its repository's local exclude
    # (relative to the project's folder); None where the program reads its instructions only from a file the project
    # may track, so a private project can't run on it.
    private_files = None
    other_instruction_paths = ()   # also checked above a blind reader's scratch folder

    def classify(self, screen):
        """"working" | "needs you" | "idle" from its terminal screen: the watcher depends on it, so it matches the
        CLI's own busy and prompt markers. Required."""
        raise NotImplementedError

    def mail_problem(self, text, *, stopped=False):
        """A current console diagnostic preventing a reply, {code, reason}, or None when unknown. Reasons contain
        only a known cause, never arbitrary console text. stopped permits diagnostics from a verified dead console."""
        return None

    # --- its models
    def model_name(self, value):
        """A model ID or alias as the model's own name, for "Default (Opus 5.5)"."""
        return value

    def own_defaults(self):
        """The model and effort the CLI uses when colony names none ({"model", "effort"}), shown as "Default (...)"."""
        return {}

    def discover(self, run=None):
        """The models it can run here, [(id, name, efforts)], asking the program and confirming each with a trivial
        call where it has no command that lists them. Without, the cards come from `models`."""
        return None

    def catalog(self):
        """discover() from the files it keeps alone, calling nothing (the daily check)."""
        return self.discover()

    def version(self):
        """Its installed version, as it prints it (None: unknown)."""
        return None

    def update(self):
        """Install its newer version beside the running one; consoles move over when idle (auto update)."""

    def signed_in(self, run=None):
        """False when it is signed out here, so its consoles can't work (None: can't tell)."""
        return None

    def answers(self, run=None, timeout=PROBE_WAIT):
        """Whether it answers a one-line prompt right now, by one tiny real call: {ok, code, reason}. ok None: no
        probe for this program. A failure says why where it can (authentication, usage-limit, network, server-error),
        so a signed-in person at a usage limit isn't told to sign in again (R125)."""
        return dict(ok=None, code=None, reason="")

    def _probe(self, cmd, run, timeout, env=None, read=None):
        import shutil
        import tempfile
        here = tempfile.mkdtemp(prefix="colony-probe-")
        try:                                    # its folder goes once it is read (Dec 7: 1,770 were left behind)
            return self._probe_in(here, cmd, run, timeout, env, read)
        finally:
            shutil.rmtree(here, ignore_errors=True)

    def _probe_in(self, here, cmd, run, timeout, env, read):
        import subprocess
        try:
            r = (run or subprocess.run)(cmd(here), input="Reply with: ok", capture_output=True, text=True,
                                        cwd=here, timeout=timeout, env=env or dict(os.environ))
        except subprocess.TimeoutExpired:
            return dict(ok=False, code="timeout", reason=f"{self.label} didn't answer within {timeout} seconds.")
        except OSError as err:
            return dict(ok=False, code="unknown", reason=f"{self.label} couldn't run ({err.__class__.__name__}).")
        said, error = read(r, here)
        if said:
            return dict(ok=True, code=None, reason="")
        texts = [error or ""] + [line for line in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines() if line.strip()]
        found = next((m for m in (_mail_reason(self, x.strip()) for x in texts if x.strip()) if m), None)
        if found:
            return dict(ok=False, **found)
        return dict(ok=False, code="unknown", reason=f"{self.label} didn't answer: {' '.join((error or '').split())[:160] or 'no reply'}")

    def signin_command(self):
        """Its native, non-model browser login argv, or None when this program has no board login yet."""
        return None

    def signin_environment(self):
        """The native login's environment; credential exchange and storage stay with the program."""
        return dict(os.environ)

    def signin_prompt(self, text):
        """Only a validated authorization URL, device code and whether stdin takes a browser code. Never raw output."""
        return {}

    def signin_input(self, code):
        """One browser authorization code for its waiting login, never a command."""
        raise ValueError("This sign-in does not accept a code on the board.")

    def signin_verified(self):
        """Whether the just-completed native login stored a sign-in, before retiring a previous source."""
        return self.signed_in()

    def signin_complete(self):
        """After verified native login, retire an old Colony override if it would shadow the new sign-in."""

    def signin_refresh(self, root):
        """Let an idle console reload the new credentials; False when background work still needs its process."""
        return True

    signin_help = "Sign in in your provider's browser, then return here."

    def sandbox_problem(self, run=None):
        """Why its sandbox can't run here, in a line (None: it can, or it has none)."""
        return None

    def catalog_freshness(self, now):
        """How fresh its own model catalog is, for Settings, calling nothing: {"fields": [(name, value)], "warnings"}."""
        return {"fields": [], "warnings": []}

    app = None                         # the app its consoles are reached from besides the board (None: none)
    reach = None                       # the setting that makes a console reachable there, as Settings names it

    # --- its console in tmux
    scrolled_marker = ""               # on screen while its view is scrolled up from the latest; the phone's ↓ follows it
    scrolls_in_tmux = False            # it draws inline and takes no mouse: its history is tmux's, a swipe scrolls that
    queue_keys = None                  # its queue of messages sent mid-turn: {"now", "back", "clear"} keys (None: no queue)
    dismiss_keys = None                # keys that put away a choice on its screen, so a message can go instead (None: none)
    enter_after = 0.3                  # seconds between typing a message and pressing Enter

    def startup_files(self, root):
        """Files its console's start reads, so a change to one restarts an idle console."""
        return []

    def stale(self, root):
        """Why its running console no longer matches how it should run, only its program knowing (None: it does)."""
        return None


    def draft(self, screen):
        """What the person half-typed in its box and didn't send, from a screen captured with its styles: "" if
        nothing, None if it can't tell. Nothing is typed into a session while there is one."""
        return ""

    def choice(self, screen):
        """The choice on screen (a trust question, a permission prompt): (question lines, options, highlighted), or
        None; the board shows it as buttons."""
        return None

    def choose(self, screen, text):
        """The keys that pick the option of choice() matching `text` (`colony choose`, the buttons, start-up)."""
        return None

    def session_model(self, name, label):
        """Put its running console on the model named `label` for this session only, the person's own default left
        as it is (conversing.py): True once it runs on it. Called with its box empty and no choice on screen, under
        console._typing. False: it can't, or didn't."""
        return False

    def activity(self, screen):
        """What it's doing now, off its screen: {"line": the current activity or None, "agents": [{"name", "detail",
        "current"}]}, the project's status."""
        return {"line": None, "agents": []}

    def elapsed(self, screen):
        """The timer its live working line shows ("3m 12s"), or None: one reading the same for 15 minutes on the
        same process means it froze, and the watcher restarts it (recovery.py)."""
        return None

    def turn_started(self, path):
        """When the current turn started according to its transcript, if the program records it."""
        return None

    def waits_for_news(self, path):
        """Whether its conversation now sits in a wait of the program's own that a line typed into its console ends."""
        return False

    def unfreeze(self, root):
        """Before a frozen console restarts, stop what runs its turn outside the console's own process if that froze
        too; False when it still answers and was kept, so the turn goes on."""
        return True

    screen_reports_background = True         # PROVIDER: false where the host or commands can work behind an idle prompt

    def busy(self, root, name):
        """Whether it is at work where its screen doesn't show it (background, a turn run elsewhere), or None."""
        return None

    def at_rest(self, root):
        """Whether nothing of its own runs for the project beyond what its screen shows (`colony close` waits for
        it); False when that can't be told."""
        return True

    def commands(self, pane):
        """The commands its agent left running from the console in `pane` (lingering.py)."""
        return []

    def let_go(self):
        """Stop what it keeps running for a project that no longer runs on it (moved to another program, or off the
        board), once that is at rest; the watcher asks every few minutes. The projects let go."""
        return []

    def keeps(self):
        """The processes it keeps running on purpose past their console's end, for projects still on it: never
        named as left behind (lingering.left)."""
        return set()

    # --- installation repair access, independent of registered projects
    def repair_status(self, home):
        """A live native repair host's connection state; unsupported programs provide no repair host."""
        raise NotImplementedError

    def repair_start(self, home, settings):
        """Ensure one detached native host, without creating a conversation or submitting work."""
        raise NotImplementedError

    def repair_pair(self, home, manual_code=None):
        """Explicitly generate/check a pairing code on the existing repair host; never persist the code."""
        raise NotImplementedError

    def repair_stop(self, home):
        """Gracefully let an idle repair host go; False preserves busy or unreachable work."""
        return True

    def repair_keeps(self, home):
        """Owned live host PIDs, checked against their recorded process start time, without native probes."""
        return set()

    def helpers(self, root):
        """Its helpers at work, [{name, what, stats}], for a program that doesn't list them on its screen (None:
        its screen says them)."""
        return None

    def assignments(self, root, name, commands):
        """What each helper with live work was given, a text each, from its records and the background
        commands that run (work.py reads them); None where helpers() says it whole."""
        return None

    def starters(self, root, name, commands, snap, now):
        """Which helper started each command that runs, by its pid: {pid: {what, name, ended, record}}, with only
        those its records tell; None while a helper, or a turn of its own, is still at work (lingering.holds_reload)."""
        return None if self.helpers(root) or not self.at_rest(root) else {}

    def resting(self, screen):
        """Whether its own turn is over though helpers it started are still at work, a screen classify() reads as
        working: what is typed now starts a new turn at once, so a refresh need not wait for the helpers (R193)."""
        return False

    # --- its records
    def conversation(self, payload):
        """Which conversation a hook ran in, and where it is kept, (id, path): for a console restarted to resume
        it (None: it can't say)."""
        return None

    def turn_text(self, payload):
        """What the agent wrote in the turn that just ended, and a key for it, (key, text): a turn that asks the
        person something shows under Waiting on you."""
        return None, ""

    def events(self, path):
        """Its conversation, from its transcript, as Chat shows it: the person's messages, the agent's prose, one
        step per tool it ran (chat.turns reads them)."""
        return []

    def history_text(self, root):
        """The session's conversation as plain text, for Select on a phone (None: tmux's own scrollback)."""
        return None

    def contexts(self, path):
        """What each of the agent's requests carried in context, from its transcript: [(at, tokens, window or
        None)], oldest first; Chat shows a turn's last under its reply."""
        return []

    def background(self, path):
        """What the agent left running in the background, and how each ended, from its transcript: [{id, kind,
        what, at, state, ended, exit}], state running until its end is read; Chat's task list."""
        return []

    def active_seconds(self, root):
        """How long its agent has spent at work in the project, all told: turns only, not time waiting for the
        person (None: it can't tell)."""
        return None

    def transcript_steps(self, path, state):
        """What one of its transcripts gained since state["at"] (bytes), state moved on, for the cleanup check
        (cleanup.py): ("cwd", folder), ("call", ts, input tokens the model took in), and ("tool", ts, kind, what,
        chars returned), kind "read" (what: a file), "search" (a folder or file, "" for the session's) or "shell" (a
        command). [] for a program whose transcripts it can't read."""
        return []

    api_host = None                   # a host its requests go to: when it takes a connection again, the network is back

    def network_stop(self, path):
        """What a network drop stopped, from its transcript: when its last turn ended on a network error its retries
        gave up on, {"key", "at", "error", "helpers", "ok_at"}; else None. The watcher types one nudge once
        api_host answers again (recovery.py)."""
        return None

    # --- its helpers, goals and fresh views
    def helper_name(self, tier):
        """The name a helper tier is started by in it (None: it has no named helpers)."""
        return None

    GENERIC_HELPERS = {}        # its own all-purpose helpers' names: {name: the colony tier placed in its stead}

    def write_helpers(self, root, tiers):
        """Keep its helper definitions at the project's tiers; returns the files changed."""
        return []

    goal_limit = None

    def goal_client(self, root, timeout=15):
        """A client for its own goal per conversation, which bounded continuation pauses and resumes; a program
        without one is continued by a wake typed into its idle console (continuation.py)."""
        raise NotImplementedError

    def idle_for_goal(self, client, thread):
        """Can the watcher confirm that only this goal, with no running turn, keeps its host busy?"""
        return False

    def hand_command(self, model, effort, cwd, out, permissions):
        """The command for a helper handed to it from another program's project (hand.py): its brief on stdin, at work
        in cwd with the project's permissions (unattended: nothing can ask), its final message written to out. None:
        it takes no handed helpers."""
        return None

    def hand_resume_command(self, model, effort, cwd, out, permissions, session):
        """The command that carries a handed helper on in its own conversation (session), paused at a usage limit
        (hand.py): its word to go on, on stdin. None: it can't, so colony never pauses its helpers there."""
        return None

    def hand_session(self, log):
        """A handed helper's conversation, from what its run printed: an id hand_resume_command takes, or None."""
        return None

    def hand_report(self, log, out):
        """For a program that can't write a handed helper's final message to out itself: keep it there, from what its
        run printed (log). Nothing where out is already written or it gave none."""
        pass

    def hand_usage(self, log):
        """Record any account limits reported in new lines of a handed helper's output."""
        pass

    def look(self, run=None):
        """Ask for the account's limits now and record them, for a program that reports them only with an answer."""
        pass

    def hand_env(self):
        """What a handed helper's run needs in its environment beyond the runner's own (its sign-in): {name: value}."""
        return {}

    def hand_changed(self, said):
        """Whether a stretch of what a handed helper's run printed shows it changing a file or committing (hand.py's
        quiet check); None where its log can't say, and then the run is never checked for going quiet."""
        return None

    def helper_start(self, payload):
        """An agent's start of one of its helpers, from the payload its PreToolUse hook is handed (hand.py):
        {"name": the helper's name, "prompt": its brief (None where it can't be read), "isolation": "worktree" where
        it asked for a worktree of its own, "description"}. None: not a helper's start."""
        return None

    def helper_brief(self, payload, prompt):
        """What its start hook prints to start the helper with this brief in place of its own (R206's notes line),
        or None where the program can't take a changed brief."""
        return None

    def hands_out(self, permissions):
        """Whether a helper its agent starts can run on another program, in a project at these permissions (hand.py).
        False where its hook can't read the brief, so its agent would start the run itself, from a shell that can't."""
        return True

    interrupt_keys = ["Escape"]         # keys that stop a turn at work, keeping its conversation (None: no way to)

    def consult(self, brief, model, effort, project, *, tools=True):
        """One fresh, stateless consultation: an empty folder, no settings or hooks, read-only; {"text", "cost",
        "usage", "error"} (colony consult). A program without it isn't offered as a consultant."""
        raise NotImplementedError

    # --- what its prompt cache costs (tokens.price): a cache read and a cache write, each as a multiple of the input
    # price of the model that read or wrote it
    def cache_rates(self, model):
        """(read, write) for a model: a read as the benchmark source lists it, else as this program's own table says,
        else a tenth of the input price; a write at CACHE_WRITE."""
        from . import bench
        m = (model or "").lower()
        read = bench.cache_read(m) if m else None
        return (read or next((r for k, r in self.CACHE_READS if k in m), 0.1), self.CACHE_WRITE)

    CACHE_READS = ()                    # (part of a model's id, its read's share of the input price), where none is listed
    CACHE_WRITE = 1.0


    # --- the research room (room.py): one locked-down pass, prompt in, text out
    room_sandbox = False                # whether the room wraps it in its OS sandbox (False: it keeps its own)

    def room_command(self, model, effort, work, out, tools=True):
        """The command for one room pass that reads its prompt on stdin, in the folder work, keeping its answer in
        the folder out if it writes one there: tools, only searching the web and reading pages; else no tools at
        all (the screen's model). Its every event, one JSON object to a line, on stdout."""
        raise NotImplementedError

    def room_login(self):
        """How a sandboxed pass signs in: (environment, [(a file to bind read-only, its path under the pass's
        HOME)])."""
        return {}, []

    def room_events(self, event):
        """The tool calls one event of a pass records: [{"tool", "input"}], and [{"refused": name}] for any the
        program refused."""
        return []

    def room_result(self, events, out):
        """A finished pass, from its events and its out folder: {"text", "usage", "error"}."""
        raise NotImplementedError

    def room_spent(self, events):
        """What a pass that never finished had spent, from its events: a usage like room_result's, or None."""
        return None


REQUIRED = ("program", "site", "label", "instructions", "models", "efforts", "command", "wire", "wired", "classify")


def _read_on(path, state, each):
    """Each complete line a transcript gained since state["at"], parsed, through each(row, state, out); a line still
    being written waits for the next look, and a transcript rewritten shorter is read afresh."""
    out = []
    try:
        size = os.path.getsize(path)
    except OSError:
        return out
    if size < state.get("at", 0):
        state.clear()
    if size == state.get("at", 0):
        return out
    state.setdefault("at", 0)
    with open(path, "rb") as fh:
        fh.seek(state["at"])
        while True:
            line, complete = read_line(fh, limit=8_000_000)
            if not complete:
                break
            state["at"] = fh.tell()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                each(row, state, out)
    return out


def _chars(content):
    """How much a tool's output put in front of the model, in characters (an image as about 1.5k tokens)."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(6000 if "image" in str(b.get("type")) else len(b.get("text") or "")
                   for b in content if isinstance(b, dict))
    return len(json.dumps(content)) if content else 0


def _stamp_of(row):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def supplies(provider, shape):
    """Whether a program does a shape its own way, rather than leaving it to colony's default."""
    return getattr(type(provider), shape, None) is not getattr(Provider, shape, None)


def shapes(provider):
    """Each shape colony asks of a program: (name, "its own" | "colony's default" | "missing")."""
    return [(n, "its own" if supplies(provider, n) else "missing" if n in REQUIRED else "colony's default")
            for n in Provider.__dict__ if not n.startswith("_")]


class ClaudeCode(Provider):
    reset_restarts_week = False        # PROVIDER: a manual refill keeps the scheduled renewal

    @staticmethod
    def transcript_prompt(event, text):
        """PROVIDER: Claude Code records task notices as user messages and wraps long inputs as pastes."""
        from . import chat
        origin = event.get("origin")
        if isinstance(origin, dict) and origin.get("kind") == "task-notification":
            return None
        return chat._typed(text)

    @staticmethod
    def delivered_prompt(event):
        """PROVIDER: a prompt taken up mid-turn appears as an attachment, without a user record."""
        from . import chat
        entry = event.get("attachment") or {}
        origin = entry.get("origin") or {}
        if (entry.get("type") != "queued_command" or event.get("isMeta") or event.get("isSidechain")
                or entry.get("commandMode", "prompt") != "prompt" or not isinstance(origin, dict)
                or origin.get("kind") != "human" or entry.get("humanTurn") is False):
            return None
        text = chat._typed(entry.get("prompt"))
        if isinstance(text, str) and not text.lstrip().startswith("[colony]"):
            return text

    def metered_turns(self, path, effort=None, model=None):
        from . import turn_usage
        return turn_usage.claude(path, effort, model)

    def finished_turn_start(self, payload):
        from . import turn_usage
        return turn_usage.claude_start(Path(payload["transcript_path"]))

    label = "Claude Code"
    accent = "#D97757"
    # Its queue, from its documentation (interactive mode, v2.1.281 on): Ctrl+X Ctrl+S sends what is queued now
    # (work that can go to the background goes on there), Up on the box's first line takes it back into the box.
    queue_keys = {"now": ["C-x", "C-s"], "back": ["Up"], "clear": "C-u"}
    # PROVIDER: Esc cancels a choice (its "Esc to cancel"): a question it asked ends its turn unanswered, a permission
    # is refused, and its box is back within a second for the person's message
    dismiss_keys = ["Escape"]

    @staticmethod
    def config_home():
        """Where Claude Code keeps its files: CLAUDE_CONFIG_DIR if set, else .claude in the home folder (on Linux,
        macOS and Windows alike)."""
        import os
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    program, site = "claude", "https://claude.com/claude-code"     # its program, and where to get it
    # Exact models by full ID, so a project keeps the model it was given; an alias ("opus") moves to whatever
    # is newest. The models colony offers are discovered (discover()); these are the ones it knows by name, and
    # are confirmed with the rest.
    models = [("claude-fable-5-1", "Fable 5.1"), ("claude-opus-5-5", "Opus 5.5"), ("claude-sonnet-5", "Sonnet 5"),
              ("claude-haiku-4-5-20251001", "Haiku 4.5")]
    aliases = {"fable": "Fable 5.1", "opus": "Opus 5.5", "sonnet": "Sonnet 5", "haiku": "Haiku 4.5"}
    # PROVIDER: Claude Code gives a session's helpers a 5-minute prompt cache unless told otherwise; helpers waiting
    # on long test runs (Bookflow's ~10-minute wait loops) rewrote their whole context at every resume. The 1-hour
    # cache, measured on two weeks of every project's transcripts (2026-11-01), nets about 11% of all colony spend;
    # projects whose helpers rarely wait lose 0.1-0.2% each. Leads already have the 1-hour cache.
    console_env = {"CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL": "1h"}
    cache_life = 3600                   # PROVIDER: the leads' 1-hour cache (its prices: cache_rates).
    #                                     Codex has none here: its cache outlasted a quiet stretch unpredictably (half
    #                                     the calls after 20-60 minutes, a third after an hour; all rollouts, Nov 25)
    # PROVIDER: Anthropic's listed cache prices (read Dec 25, R203), against the model's input price: a read 0.025x on
    # Fable 5.2 and 5.1, 0.05x on Opus and Sonnet 5.6 and 5.5, 0.1x on other models; a write 2x for the one-hour cache,
    # 1.25x for the five-minute. Its consoles and helpers write the one-hour kind (console_env; 0.13% of a week's
    # writes were five-minute, Nov 30), and colony's ledger keeps one write count: every write at the one-hour rate.
    CACHE_READS = (("fable-5-2", 0.025), ("fable-5-1", 0.025), ("opus-5-6", 0.05), ("opus-5-5", 0.05),
                   ("sonnet-5-6", 0.05), ("sonnet-5-5", 0.05))
    CACHE_WRITE = 2.0

    efforts = ["low", "medium", "high", "xhigh", "max"]
    mark = "❯"                                  # how it marks the highlighted option of a choice
    instructions = "CLAUDE.md"                  # the file it reads a project's instructions from
    # Claude Code runs these and puts what they print in the agent's context: delivery needs no memory.
    # SessionStart gives the backlog at start; UserPromptSubmit gives what is new before every turn.
    # Stop runs when a turn ends: `colony turn` records the turn if it asks the person something.
    # Shown on screen while its view is scrolled up from the latest; the console's ↓ follows it.
    scrolled_marker = "Jump to bottom"
    app, reach = "the Claude app", "Remote Control"
    hooks = {"SessionStart": "colony notes --deliver --session", "UserPromptSubmit": "colony notes --deliver",
             "Stop": "colony turn", "PreCompact": "colony context --hook before --console claude"}
    # PROVIDER: Claude Code's shell tool is Bash; run_in_background runs it without blocking, and its notice wakes the
    # agent when it finishes.
    # PROVIDER: its helpers start through the Agent tool (Task in older versions): a colony tier going to another
    # program this time is caught there (hand.py).
    # PROVIDER: SendMessage resumes a helper that has handed in, carrying its whole conversation (R205).
    tool_hooks = {"PreToolUse": [("Bash", "colony context --hook wait --console claude"), ("Agent|Task", "colony hand --hook"),
                                 ("SendMessage", "colony context --hook resume --console claude")]}
    SHELL_TOOLS, SHELL_BACKGROUND = ("Bash",), "run_in_background"
    WAIT_FREE = ("Waiting on a clock means coming back to check. Run it in the background and end your turn, and "
                 "you're woken when it finishes. Or wait inside one command until it's true: "
                 "`until <check>; do sleep 2; done`.")

    def gather(self, root, dest):
        """PROVIDER: Claude Code follows directory links at its path-derived project keys."""
        from .migrate import claude_key
        dest = Path(dest).resolve()
        folder, prefix = self.config_home() / "projects", claude_key(root)
        paths = [p for p in folder.iterdir() if p.is_dir() and (p.name == prefix or p.name.startswith(prefix + "-"))] if folder.is_dir() else []
        for path in paths:
            target = dest / path.name
            if path.is_symlink() and path.resolve().is_relative_to(dest):
                continue
            if path.is_symlink() or target.exists():
                raise ValueError(f"Claude Code history already exists elsewhere: {path.name}")
        dest.mkdir(parents=True, exist_ok=True)
        for path in paths:
            if not path.is_symlink():
                target = dest / path.name
                path.rename(target)
                path.symlink_to(target, target_is_directory=True)
        return dest

    def carry_trust(self, old, new):
        """PROVIDER: a moved folder keeps the trust the person gave it (Claude Code asks again at a path it hasn't
        seen, "No, exit" first, and the console waits there). Only that one answer is copied to the new path; the rest
        of the file stays as Claude Code wrote it. True when it was carried."""
        path = self.global_config()
        try:
            data = json.loads(path.read_text())
            folders = data["projects"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not isinstance(folders, dict):
            return False
        def accepted(place):
            entry = folders.get(str(place))
            return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True
        # it keys a folder by its real path; trusting a folder trusts what is inside it, so the old place counts as
        # trusted through any folder above it
        olds = dict.fromkeys([Path(old), Path(old).resolve()])
        key = str(Path(new).resolve())
        if accepted(key) or not any(accepted(p) for o in olds for p in [o, *o.parents]):
            return False
        entry = folders.get(key)
        folders[key] = {**(entry if isinstance(entry, dict) else {}), "hasTrustDialogAccepted": True}
        part = path.with_name(path.name + ".colony-part")
        part.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        os.chmod(part, path.stat().st_mode & 0o777)
        os.replace(part, path)          # whole or not at all: a running claude reads it at any moment
        return True

    def repoint_history(self, old, new):
        """PROVIDER: keep the old Claude Code key usable by a console still appending there, and the folder's trust."""
        pairs, said = self._repoint_conversations(old, new)
        if str(old) != str(new) and self.carry_trust(old, new):
            said = said + ["Claude Code's trust of the folder carried to the new place"]
        return pairs, said

    def _repoint_conversations(self, old, new):
        from .migrate import claude_key
        folder = self.config_home() / "projects"
        was, now = folder / claude_key(old), folder / claude_key(new)
        if was == now or not was.is_dir():
            return [], []
        if now.exists():
            if was.resolve() != now.resolve():
                raise ValueError("the destination already has Claude Code history")
            return [(str(was), str(now))], []
        if was.is_symlink():
            now.symlink_to(was.resolve(), target_is_directory=True)
        else:
            was.rename(now)
            was.symlink_to(now, target_is_directory=True)
        return [(str(was), str(now))], [f"Claude Code's conversations moved to {now.name}"]

    # PROVIDER: Claude Code deletes a conversation this long after its last use (cleanupPeriodDays, 30 by default)
    forgets_after = 30 * 86400

    def transcripts(self, root):
        """PROVIDER: Claude Code keeps a folder's conversations as one file each under the folder's key (a helper's
        in a folder of its own beside them, not the project's conversation)."""
        from . import board
        from .migrate import claude_key
        folder = self.config_home() / 'projects' / claude_key(board.workdir(root))
        return sorted(folder.glob('*.jsonl'), key=lambda f: f.stat().st_mtime) if folder.is_dir() else []

    def kept(self, roots):
        """PROVIDER: Claude Code keeps a folder of conversations for each folder it ran in, its helpers' inside: each
        to the project whose folder's key starts its name, the longest (a worktree inside a project has a key of its
        own that starts with the project's; a project inside another, a longer one)."""
        from . import board
        from .migrate import claude_key
        keys = sorted(((claude_key(board.workdir(r)), r) for r in roots), key=lambda x: -len(x[0]))
        folder, out = self.config_home() / 'projects', {}
        for d in (folder.iterdir() if folder.is_dir() else ()):
            r = next((r for k, r in keys if d.name == k or d.name.startswith(k + '-')), None)
            if r is not None:
                out.setdefault(r, []).append(d)
        return out

    def scratch(self, roots):
        """PROVIDER: Claude Code keeps its scratch (a session's scratchpad, its background commands' output) in
        claude-UID/ under $CLAUDE_CODE_TMPDIR, else the system's temp folder ($TMPDIR, else /tmp), a folder for each
        folder it ran in, named by that folder's key and holding a folder for each session. Under /tmp each goes to
        the project whose key starts its name, the longest (as kept() does); under a project's own temp folder (its
        consoles' TMPDIR, R210) every one is that project's."""
        from . import board, maintenance
        from .migrate import claude_key
        keys = sorted(((claude_key(board.workdir(r)), r) for r in roots), key=lambda x: -len(x[0]))
        mine, out = f'claude-{os.getuid()}', {}
        shared = self.scratch_container()
        for d in (shared.iterdir() if maintenance._ours(shared) else ()):
            r = next((r for k, r in keys if d.name == k or d.name.startswith(k + '-')), None)
            if r is not None and maintenance._ours(d):
                out.setdefault(r, []).append(d)
        for r in roots:
            for project in maintenance.temp_dirs(r):
                own = project / mine
                for d in (own.iterdir() if maintenance._ours(own) else ()):
                    if d.name.startswith('-') and maintenance._ours(d):
                        out.setdefault(r, []).append(d)
        return out

    def scratch_container(self):
        """PROVIDER: Claude Code's shared scratch sits beside colony's own."""
        from . import maintenance
        return maintenance.TEMP.parent / f"claude-{os.getuid()}"

    def live_scratch(self, root):
        """PROVIDER: Claude Code names a session's scratch folder by its conversation's id: the one its hooks last
        recorded for the project (context.session) and the one its console would resume (saved_conversation)."""
        from . import console, context
        ids = set()
        try:
            s = context.session(root) or {}
            if s.get('provider') == 'claude' and s.get('id'):
                ids.add(s['id'])
        except Exception:
            pass
        try:
            ids.add((console.saved_conversation(root, 'claude') or {}).get('conversation'))
        except Exception:
            pass
        return {i for i in ids if i}

    # PROVIDER: what Claude Code wraps around a message that is not the person's or the agent's own words
    NOT_SAID = re.compile(r'<(system-reminder|local-command-stdout|local-command-caveat|command-message|command-args)>'
                          r'.*?</\1>', re.S)

    def history_events(self, record):
        """PROVIDER: Claude Code marks a compaction with a compact_boundary record, then its summary as a user message
        (isCompactSummary); tool results come back as user messages and are not the person's."""
        kind = record.get('type')
        if kind == 'system' and record.get('subtype') == 'compact_boundary':
            return [('boundary', '')]
        if kind not in ('user', 'assistant') or record.get('isMeta'):
            return []
        content = (record.get('message') or {}).get('content')
        parts = [{'type': 'text', 'text': content}] if isinstance(content, str) else content or []
        out = []
        for c in parts:
            if not isinstance(c, dict):
                continue
            if c.get('type') == 'text':
                text = self.NOT_SAID.sub('', c.get('text') or '').strip()
                if text:
                    out.append(('summary' if record.get('isCompactSummary') else
                                'message' if kind == 'user' else 'reply', text))
            elif c.get('type') == 'tool_use':
                i = c.get('input') or {}
                line = (i.get('command') or '').strip().splitlines()[:1] if c.get('name') == 'Bash' else \
                    [f"{c.get('name')} {i.get('file_path')}"] if i.get('file_path') and c.get('name') in ('Edit', 'Write') else []
                out += [('ran', line[0][:200])] if line else []
        return out

    def verify_history(self, root):
        """PROVIDER: Claude Code's resume lookup is a session file under the cwd's key."""
        from . import board, console
        from .migrate import claude_key
        saved = console.saved_conversation(root, 'claude')
        if not saved:
            return False
        path = self.config_home() / 'projects' / claude_key(board.workdir(root)) / (saved['conversation'] + '.jsonl')
        return path.is_file() and path.resolve() == Path(saved['transcript']).resolve()

    # PROVIDER: Claude Code asks these once per machine and once per folder. Its onboarding and each folder's trust are
    # kept in its global config (.claude.json, beside the sign-in's account, user ID and tokens); its theme and the
    # bypass-permissions acceptance in its settings (settings.json in its config folder, read on this machine
    # 2026-10-31). Only these answers travel.
    FIRST_RUN = ("hasCompletedOnboarding", "lastOnboardingVersion")
    FIRST_RUN_SETTINGS = ("theme", "skipDangerousModePermissionPrompt")
    FOLDER_TRUST = ("hasTrustDialogAccepted", "hasCompletedProjectOnboarding")

    @classmethod
    def global_config(cls):
        """Claude Code's global config: .claude.json in CLAUDE_CONFIG_DIR where that is set, else in the home folder."""
        folder = os.environ.get("CLAUDE_CONFIG_DIR")
        return Path(folder) / ".claude.json" if folder else Path.home() / ".claude.json"

    def first_run(self, folders):
        try:
            config = json.loads(self.global_config().read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(config, dict):
            return None
        folders = [str(f).rstrip("/") for f in folders]
        trust = {path: {k: row[k] for k in self.FOLDER_TRUST if k in row}
                 for path, row in (config.get("projects") or {}).items()
                 if isinstance(row, dict) and any(path == f or path.startswith(f + "/") for f in folders)}
        state = {k: config[k] for k in self.FIRST_RUN if k in config}
        if trust := {path: row for path, row in trust.items() if row}:
            state["projects"] = trust
        try:
            settings = json.loads((Path(self.config_home()) / "settings.json").read_text())
        except (OSError, ValueError):
            settings = {}
        if isinstance(settings, dict) and (kept := {k: settings[k] for k in self.FIRST_RUN_SETTINGS if k in settings}):
            state["settings"] = kept
        return state or None

    def restore_first_run(self, state):
        path = self.global_config()
        try:
            config = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, ValueError):
            return f"{path} couldn't be read, so Claude Code's first-run answers weren't added to it"
        if not isinstance(config, dict):
            return None
        added, trusted, told = 0, 0, []
        for k in self.FIRST_RUN:
            if k in state and k not in config:
                config[k], added = state[k], added + 1
        if added:
            told.append("onboarding")
        had = "projects" in config
        projects = config.setdefault("projects", {})
        for folder, row in (state.get("projects") or {}).items() if isinstance(projects, dict) else ():
            here = projects.setdefault(folder, {})
            if not isinstance(here, dict):
                continue
            gained = [k for k in self.FOLDER_TRUST if k in row and k not in here]
            for k in gained:
                here[k], added = row[k], added + 1
            trusted += bool(gained)
        if not projects and not had:
            config.pop("projects")
        if added:
            self._write_private(path, config)              # it also holds the sign-in's account
        spath, chosen = Path(self.config_home()) / "settings.json", 0
        try:
            settings = json.loads(spath.read_text()) if spath.exists() else {}
        except (OSError, ValueError):
            settings = None
        if isinstance(settings, dict):
            for k, v in (state.get("settings") or {}).items():
                if k in self.FIRST_RUN_SETTINGS and k not in settings:
                    settings[k], chosen = v, chosen + 1
                    told.append({"theme": "theme", "skipDangerousModePermissionPrompt":
                                 "bypass-permissions acceptance"}[k])
            if chosen:
                self._write_private(spath, settings)
        if not added and not chosen:
            return None
        if trusted:
            told.append(f"trust in {trusted} of the archive's folders")
        listed = told[0] if len(told) == 1 else ", ".join(told[:-1]) + " and " + told[-1]
        return f"Claude Code's first-run answers ({listed}) added, keeping those already here"

    @staticmethod
    def _write_private(path, data):
        partial = path.with_name(path.name + ".colony-part")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        if path.exists():
            os.chmod(partial, path.stat().st_mode & 0o777)
        partial.replace(path)

    def command(self, label, s, resume=None, root=None):
        """The person's own `claude` with the project's choices: permissions, Remote Control, model, effort;
        with resume, back in that conversation."""
        from .board import PERMISSIONS
        parts = ["claude"] + (["--resume", shlex.quote(resume)] if resume else [])
        if root:
            from . import lead
            if str(Path(root).resolve()) == lead.info(root)['lead'] and lead.plan_root(root) != Path(root):
                parts += ['--add-dir', shlex.quote(str(lead.plan_root(root)))]
            for workspace in lead.workspaces(root):
                parts += ['--add-dir', shlex.quote(str(workspace))]
        if self.token() and not s.get("remote"):
            # the long-lived sign-in, read from its file as the console starts: never written into the command. Not
            # where Remote Control is on: Claude Code refuses it there ("Remote Control requires a full-scope login
            # token. Long-lived tokens ... are limited to inference-only"), so those consoles keep the browser sign-in
            parts.insert(0, f'{self.TOKEN_ENV}="$(cat {shlex.quote(str(self.token_path()))})"')
        if PERMISSIONS.get(s.get("permissions") or "ask"):
            parts += ["--permission-mode", PERMISSIONS[s["permissions"]]]
        if s.get("remote"):
            parts += ["--remote-control", shlex.quote(label.lstrip("- ") or "colony")]   # "-x" would read as an option
        if s.get("model"):
            parts += ["--model", shlex.quote(s["model"])]
        if s.get("effort"):
            parts += ["--effort", shlex.quote(s["effort"])]
        if s.get("autocompact"):
            parts += ["--autocompact", shlex.quote(s["autocompact"])]     # how large its conversation may grow
        from . import connections                       # the outside services granted it, the person's own denied
        parts += [shlex.quote(x) for x in connections.claude_args(root)]
        return " ".join(parts)

    def wire(self, root, protocol, private=False):
        """The colony protocol in CLAUDE.md (an older block brought up to date in place) and the delivery hooks
        in .claude/settings.json, added to whatever the project already has. Private, they go in CLAUDE.local.md and
        .claude/settings.local.json, which Claude Code reads beside the shared ones, and come out of the shared ones
        if an earlier wiring put them there."""
        block = protocol.lstrip("\n")
        if block:                                  # nothing to deploy: left as it is
            if private:
                _cut(root / "CLAUDE.md", self.HEADINGS)
            _place(root / ("CLAUDE.local.md" if private else "CLAUDE.md"), block, self.HEADINGS)
        shared = root / ".claude" / "settings.json"
        settings = root / ".claude" / "settings.local.json" if private else shared
        settings.parent.mkdir(exist_ok=True)
        cfg = json.loads(settings.read_text()) if settings.exists() else {}
        for event, wanted in hook_entries(self).items():
            entries = cfg.setdefault("hooks", {}).setdefault(event, [])
            for entry in wanted:
                command = entry["hooks"][0]["command"]
                if not any(h.get("command") == command for e in entries for h in e.get("hooks", [])):
                    entries.append(entry)
        # PROVIDER: Claude Code hands its usage limits only to its status line; colony's records them and shows
        # the person's own status line, if they set one. A project that set its own keeps it.
        own = json.loads(shared.read_text()).get("statusLine") if private and shared.exists() else None
        if not own or own.get("command") == "colony statusline":
            cfg.setdefault("statusLine", {"type": "command", "command": "colony statusline"})
        # PROVIDER: Claude Code also loads the CLAUDE.md of every folder above the project, so one inside colony's
        # source folder (projects/, where new ones go) would read colony's own development rules and the protocol a
        # second time on every request. Its settings skip that one file, at colony's path now; colony keeps its own.
        colony_md, excluded = str(SOURCE / "CLAUDE.md"), cfg.get("claudeMdExcludes") or []
        inside = SOURCE in Path(root).resolve().parents
        if inside and colony_md not in excluded:
            cfg["claudeMdExcludes"] = excluded + [colony_md]
        elif not inside and colony_md in excluded:             # moved out of colony's folder, or colony itself
            cfg["claudeMdExcludes"] = [p for p in excluded if p != colony_md]
            if not cfg["claudeMdExcludes"]:
                del cfg["claudeMdExcludes"]
        _keep(settings, json.dumps(cfg, indent=2) + "\n")
        if private and shared.exists():
            self._unhook(shared)

    HEADINGS = ("## This project is part of a colony", "## The board")
    private_files = ("CLAUDE.local.md", ".claude/settings.local.json", ".claude/agents/colony-*.md")
    other_instruction_paths = ("CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules")

    def strip_instructions(self, root):
        # PROVIDER: Claude Code reads both the shared and local files.
        _cut(root / self.instructions, self.HEADINGS)
        _cut(root / "CLAUDE.local.md", self.HEADINGS)

    def _unhook(self, settings):
        """Colony's hooks and status line taken out of a shared settings file, the rest left; rewritten only if
        they were there."""
        cfg = json.loads(settings.read_text())
        ours = {e["hooks"][0]["command"] for entries in hook_entries(self).values() for e in entries}
        hooks, found = cfg.get("hooks", {}), False
        for event in list(hooks):
            for entry in hooks[event]:
                kept = [h for h in entry.get("hooks", []) if h.get("command") not in ours]
                found |= len(kept) != len(entry.get("hooks", []))
                entry["hooks"] = kept
            hooks[event] = [e for e in hooks[event] if e.get("hooks")]
            if not hooks[event]:
                del hooks[event]
        if "hooks" in cfg and not hooks:
            del cfg["hooks"]
        if (cfg.get("statusLine") or {}).get("command") == "colony statusline":
            del cfg["statusLine"]
            found = True
        if found:
            _keep(settings, json.dumps(cfg, indent=2) + "\n" if cfg else "")

    HELPER_CALL = "start one by its name (the Agent tool's subagent_type)"
    # PROVIDER: Claude Code's own all-purpose helper, placed as routine: four started so ran a project's rehearsal on
    # Claude while its week was on course to run out and Codex had room (Dec 10)
    GENERIC_HELPERS = {"general-purpose": "routine"}

    def helper_start(self, payload):
        """PROVIDER: the Agent tool's input: subagent_type, prompt, isolation, description, all readable."""
        given = payload.get("tool_input") or {}
        return {"name": given.get("subagent_type"), "prompt": given.get("prompt") or "",
                "isolation": given.get("isolation"), "description": given.get("description") or ""}

    def helper_brief(self, payload, prompt):
        """PROVIDER: PreToolUse's updatedInput, with no permission decision: the helper starts on this brief and
        nothing else about the start changes (checked live on 2.1.332, Nov 28: the helper read the added line)."""
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": dict(
            payload.get("tool_input") or {}, prompt=prompt)}})

    # PROVIDER: a helper handed to Claude Code from another program's project (hand.py) runs headless (-p), its brief
    # on stdin, with the user's settings only: the project's would run colony's console hooks (notes delivered, turns
    # recorded) for a helper. Nothing can ask, so the project's "ask" and "edits" are its acceptEdits: edits in its
    # folder, anything else only where the person's own rules allow it. It writes its final message to no file:
    # stream-json puts its session id in the log as it starts (for a pause at its limit) and its result at the end,
    # kept at out by hand_report.
    HAND_PERMISSIONS = {"ask": "acceptEdits", "edits": "acceptEdits", "auto": "auto", "all": "bypassPermissions",
                        "plan": "plan"}

    def _hand(self, model, effort, permissions, resume=None):
        return [self.program, "-p", *(["--resume", resume] if resume else []), "--model", model,
                *(["--effort", effort] if effort else []),
                "--permission-mode", self.HAND_PERMISSIONS.get(permissions or "ask", "acceptEdits"),
                "--setting-sources", "user", "--settings", json.dumps({"hooks": hand_hooks(self)}),
                "--output-format", "stream-json", "--verbose"]

    def hand_command(self, model, effort, cwd, out, permissions):
        """PROVIDER: run in cwd by its runner (Claude Code takes no folder flag); see HAND_PERMISSIONS."""
        return self._hand(model, effort, permissions)

    def hand_resume_command(self, model, effort, cwd, out, permissions, session):
        """PROVIDER: the same, carried on in its conversation by --resume, its word to go on on stdin."""
        return self._hand(model, effort, permissions, resume=session)

    def hand_session(self, log):
        """PROVIDER: stream-json's first event (system init) names the session; so does each later one."""
        m = re.search(r'"session_id"\s*:\s*"([0-9a-f-]{36})"', log or "")
        return m.group(1) if m else None

    def hand_changed(self, said):
        """PROVIDER: stream-json names each tool it uses: an edit or a write, or a commit in a command."""
        return bool(re.search(r'"name"\s*:\s*"(?:Edit|Write|MultiEdit|NotebookEdit)"|\bgit (?:-C \S+ )?commit\b', said or ""))

    def hand_usage(self, log):
        """PROVIDER: headless Claude Code reports fractions in stream-json, without a status line."""
        from . import usage
        for line in log.splitlines():
            if '"rate_limit_event"' not in line:
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
                    continue
                at = _stamp_of({"timestamp": event.get("written_at")})
                windows = event["rate_limit_info"]["unifiedWindows"]
            except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
                continue
            if not at or not isinstance(windows, dict):
                continue
            limits = {}
            for name in usage.NAMES:
                window = windows.get(name)
                if not isinstance(window, dict):
                    continue
                used, reset = window.get("utilization"), window.get("resetsAt")
                if (type(used) in (float, int) and 0 <= used <= 1
                        and type(reset) in (float, int) and at < reset < float("inf")):
                    limits[name] = dict(used_percentage=round(100 * used, 6), resets_at=reset)
            if limits:
                usage.record_claude({"rate_limits": limits}, observed_at=at)

    def look(self, run=None):
        """PROVIDER: one word asked of the smallest model, with no tools, settings or memory ($0.0001, measured Dec 27).
        At the limit it is refused, at no cost, and the refusal carries the week's use all the same."""
        def read(r, here):
            self.hand_usage(r.stdout or "")
            return True, ""
        env = dict(os.environ, **({self.TOKEN_ENV: self.token()} if self.token() else {}))
        self._probe(lambda here: [self.program, "-p", "--model", "haiku", "--setting-sources", "", "--strict-mcp-config",
                                  "--tools", "", "--system-prompt", "Answer in one word.", "--no-session-persistence",
                                  "--output-format", "stream-json", "--verbose"], run, PROBE_WAIT, env, read)

    def hand_report(self, log, out):
        """PROVIDER: its final message is the last result event's result; one marked is_error is no report."""
        out = Path(out)
        if out.exists():
            return
        for line in reversed((log or "").strip().splitlines()):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("type") == "result":
                if not d.get("is_error") and str(d.get("result") or "").strip():
                    out.write_text(str(d["result"]))
                return

    def hand_env(self):
        """PROVIDER: the long-lived sign-in where the person gave one, as its consoles get it; else its own sign-in."""
        return {self.TOKEN_ENV: self.token()} if self.token() else {}

    # PROVIDER: Claude Code's long-lived sign-in (claude setup-token, on a subscription), so its consoles aren't
    # signed out every week or so; given to each as it starts, from a file only the person can read.
    TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
    TOKEN_STEPS = [("In a terminal on this machine, run `claude setup-token` and sign in in the browser it opens", None),
                   ("Copy the token it prints", None),
                   ("Paste it below and save: colony checks it with one tiny call, keeps it on this machine only, and "
                    "starts each Claude Code console with it from then on (each moves over once it sits idle)", None)]

    @staticmethod
    def token_path():
        from .board import secrets
        return secrets() / "claude-token"

    def token(self):
        try:
            return self.token_path().read_text().strip() or None
        except OSError:
            return None

    def set_token(self, token):
        """Keep the long-lived token, readable by the person alone; empty removes it."""
        import os
        p = self.token_path()
        if not token.strip():
            p.unlink(missing_ok=True)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(token.strip() + "\n")
        p.chmod(0o600)

    def check_token(self, token, run=None):
        """Whether a token signs in, by one tiny call on it (Claude Code's own status doesn't check). Returns
        (ok, why)."""
        import os
        import subprocess
        import tempfile
        env = dict(os.environ, **{self.TOKEN_ENV: token.strip()})
        try:
            from . import bench
            cheap = (bench.tiers_for("claude").get("rote") or {}).get("model")     # the cheapest worth its points
            with tempfile.TemporaryDirectory(prefix="colony-token-") as here:
                r = (run or subprocess.run)([self.program, "-p", *(["--model", cheap] if cheap else []),
                                             "--setting-sources", "", "--output-format", "json"], input="Reply with: ok",
                                            capture_output=True, text=True, env=env, cwd=here, timeout=120)
            d = json.loads(r.stdout or "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as err:
            return False, f"the check couldn't run ({err.__class__.__name__})"
        if d.get("is_error") or not d.get("result"):
            return False, (d.get("result") or r.stderr or "the token was refused").strip()[:200]
        return True, "signed in"

    def answers(self, run=None, timeout=PROBE_WAIT):
        from . import bench
        cheap = (bench.tiers_for("claude").get("rote") or {}).get("model") or "haiku"

        def read(r, here):
            try:
                d = json.loads(r.stdout or "{}")
            except ValueError:
                return False, (r.stderr or r.stdout or "").strip()
            return bool(d.get("result")) and not d.get("is_error"), str(d.get("result") or "")
        env = dict(os.environ)
        if token := self.token():
            env[self.TOKEN_ENV] = token
        return self._probe(lambda here: [self.program, "-p", "--model", cheap, "--setting-sources", "",
                                         "--output-format", "json"], run, timeout, env, read)

    def signed_in(self, run=None):
        """Whether Claude Code is signed in here, by its own status (no tokens spent)."""
        env = dict(os.environ)
        if token := self.token():
            env[self.TOKEN_ENV] = token
        return self._signin_status(env, run)

    def _signin_status(self, env, run=None):
        import subprocess
        try:
            result = (run or subprocess.run)([self.program, "auth", "status", "--json"],
                                            env=env, capture_output=True, text=True, timeout=15)
            data = json.loads(result.stdout or "{}")
            value = data.get("loggedIn") if isinstance(data, dict) else None
            return value if isinstance(value, bool) else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    # PROVIDER: Claude's own login supports a remote browser and an authorization code pasted into stdin.
    def signin_command(self):
        return [self.program, "auth", "login", "--claudeai"]

    def signin_environment(self):
        env = _signin_environment()
        env["CLAUDE_CONFIG_DIR"] = str(self.config_home())
        env["BROWSER"] = "true"                 # the board shows the URL; never open a browser on the server
        return env

    signin_help = "Tap Open provider sign-in. Copy the code Claude shows, then return here and paste it below."

    def signin_prompt(self, text):
        url = _signin_url(text, {("claude.ai", "/oauth/authorize"),
                                 ("claude.com", "/cai/oauth/authorize"),
                                 ("platform.claude.com", "/oauth/authorize")})
        return {"url": url, "accept_code": True} if url else {}

    def signin_input(self, code):
        code = code.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.~+/=-]{8,2048}#[A-Za-z0-9_.~+/=-]{8,2048}", code):
            raise ValueError("Paste the one-time code from the Claude sign-in page.")
        return code + "\n"

    def signin_verified(self):
        return self._signin_status(self.signin_environment())

    def signin_complete(self):
        self.set_token("")                       # only after the native login has succeeded and been verified


    def update(self):
        """Install the newest Claude Code beside the running one (its own updater)."""
        return _run([self.program, "update"], timeout=600)

    def startup_files(self, root):
        """What Claude Code reads only when it starts, among what colony writes: the tier helpers."""
        return [root / ".claude" / "agents" / f"{self.helper_name(t)}.md" for t in self.HELPER_BRIEF]
    HELPER_BRIEF = {"routine": "ordinary work: building, editing, looking things up across files",
                    "step-up": "one turn of diagnosis where work has stalled, been retried or redone, or needs the strongest reasoning here: names the next step, builds nothing",
                    "chores": "simple work that takes minor discernment: small edits, short clear instructions, light checks",
                    "rote": "clear, mechanical tasks: copying, renaming, running a named command or test, simple lookups"}

    @staticmethod
    def helper_name(tier):
        return "colony-" + tier.replace("-", "")

    def write_helpers(self, root, tiers):
        """A helper definition per tier in .claude/agents, so a helper runs at exactly its tier's model and effort
        (the Agent tool picks a model only by alias, and no effort). Rewritten when a tier changes; a tier colony
        can't fill leaves no file. Returns the files it changed."""
        from . import compaction
        changed = []
        for tier, brief in self.HELPER_BRIEF.items():
            t = tiers.get(tier)
            changed += _keep(root / ".claude" / "agents" / f"{self.helper_name(tier)}.md", t and (
                f"---\nname: {self.helper_name(tier)}\ndescription: Colony's {tier} tier: {brief}.\n"
                f"model: {t['model']}\n" + (f"effort: {t['effort']}\n" if t.get("effort") else "")
                # PROVIDER: Claude Code's per-agent compaction size; colony's hook picks the moment (R205)
                + f"autoCompactWindow: {compaction.WINDOW}\n"
                + "---\n\n" + helper_body(root, tier) + "\n"
                "<!-- written by colony from this project's tiers (colony models); edits here are replaced -->\n"))
        return changed

    def version(self):
        return _run([self.program, "--version"])

    # PROVIDER: past 10,000 characters of a hook's text, Claude Code hands its agent a 2,000-character preview and the
    # path of a file holding the rest (2.1.339; R236: 230 of ~350 lead starts lost the person's rules that way).
    hook_shown = 10_000

    def probe_hook_shown(self):
        """R238: Claude Code started against a stand-in for its API (no account, no model), with two SessionStart hooks
        printing hook_shown characters and one more: how much of each reached its request."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory(prefix="colony-fact-") as folder:
            folder = Path(folder)
            texts, hooks = _hook_texts(folder, (self.hook_shown, self.hook_shown + 1))
            (folder / "config").mkdir()
            (folder / "config" / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": hooks}}))
            refuse = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": "stand-in"}})
            with _StandIn(lambda path, n: (400, "application/json", refuse.encode())) as stand:
                env = _probe_env(folder, ("ANTHROPIC_", "CLAUDE", "COLONY_"), CLAUDE_CONFIG_DIR=str(folder / "config"),
                                 ANTHROPIC_BASE_URL=stand.url, ANTHROPIC_API_KEY="stand-in", DISABLE_AUTOUPDATER="1",
                                 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
                subprocess.run([self.program, "-p", "hi", "--max-turns", "1"], cwd=folder, env=env, capture_output=True,
                               timeout=PROBE_WAIT, stdin=subprocess.DEVNULL)
            return _hook_reading(stand.requests, texts)

    def catalog(self):
        """The model menu Claude Code keeps for this account (~/.claude/cache/model-catalog/*-cc.json), refreshed
        by Claude Code itself: each model with its effort levels. Its main section only; older models it keeps
        under "more models" are left out. None if there's no such file or it can't be read. PROVIDER: Claude
        Code's own cache, undocumented; discover() falls back to asking when it isn't there."""
        files = sorted((self.config_home() / "cache" / "model-catalog").glob("*-cc.json"),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files:
            try:
                models = json.loads(f.read_text())["catalog"]["config"]["models"]
                return [(m["id"], m.get("name") or _label(m["id"]),
                         [o["id"] for o in ((m.get("thinking") or {}).get("effort_options") or [])])
                        for m in models if m.get("section", "main") == "main" and m.get("id")]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return None

    def discover(self, run=None):
        """The models this account can run: Claude Code's own model menu when it's there (free, exact). Otherwise
        it's asked once for the IDs it knows, the ones colony knows are added, and each is started with a trivial
        request whose report names the model that answered; only those confirmed are kept (a few tiny calls)."""
        import re
        import tempfile
        if run is None and (menu := self.catalog()):
            return menu
        run = run or _run
        base = [self.program, "-p", "--setting-sources", ""]
        found = []
        with tempfile.TemporaryDirectory(prefix="colony-models-") as here:     # no project's settings or hooks
            said = run(base + ["List the exact model IDs that Claude Code can be started with through --model on this "
                               "installation, one per line, nothing else."], cwd=here)
            asked = re.findall(r"\bclaude-[a-z0-9][a-z0-9.-]*[a-z0-9]\b", said or "")
            for mid in dict.fromkeys(asked + [m for m, _ in self.models]):
                out = run(base + ["--model", mid, "--output-format", "json", "Reply with the single word: ok"], cwd=here)
                try:
                    used = list((json.loads(out).get("modelUsage") or {}).keys())
                except (ValueError, TypeError, AttributeError):
                    used = []
                if any(u == mid or u.startswith(mid) for u in used):
                    found.append((mid, self.model_name(mid) if mid in dict(self.models) else _label(mid),
                                  [e for e in self.efforts]))
        return found

    def consult(self, brief, model, effort, project, run=None, *, tools=True):
        """One fresh, stateless consultation: in an empty folder with none of the project's settings or hooks (so
        it can't take the person's notes or act as the project's agent), reading the project only by path.
        Returns the answer and what it cost."""
        import subprocess
        import tempfile
        cmd = [self.program, "-p", "--model", model, "--effort", effort, "--setting-sources", "", "--output-format", "json",
               "--strict-mcp-config",       # none of the person's connectors: it reads the project, and they cost every step
               "--add-dir", str(project), "--allowedTools", "Read,Grep,Glob",
               "--disallowedTools", "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Agent"]
        if not tools:
            cmd += ["--tools", "", "--no-session-persistence"]
        try:
            import os
            env = dict(os.environ, **({self.TOKEN_ENV: self.token()} if self.token() else {}))
            from . import tokens
            with tempfile.TemporaryDirectory(prefix=tokens.consult_prefix()) as here:
                out = (run or subprocess.run)(cmd, input=brief, capture_output=True, text=True, cwd=here, env=env,
                                              timeout=1800).stdout
            d = json.loads(out)
            if not tools:  # --no-session-persistence leaves no transcript for the usage reader
                tokens.note("claude", d.get("usage"), "consult")
        except (ValueError, OSError, subprocess.TimeoutExpired) as err:
            return {"text": "", "cost": None, "error": f"{err.__class__.__name__}"}
        if d.get("is_error"):
            # PROVIDER: Claude Code marks a failed run is_error, often with subtype "success" and the failure as its
            # result ("API Error: Can't reach the API server"): that is the reason, never an answer
            why = " ".join((d.get("result") or "").split())[:200]
            return {"text": "", "cost": d.get("total_cost_usd"), "usage": d.get("usage"),
                    "error": why or (d.get("subtype") if d.get("subtype") != "success" else "") or "error"}
        return {"text": d.get("result") or "", "cost": d.get("total_cost_usd"), "usage": d.get("usage"), "error": None}

    # PROVIDER: Claude Code holds a process to the tools it's given. The scout's: search and fetch, and nothing else
    # (no shell, edits, local files, MCP servers or helpers); anything else that would ask is refused unasked.
    SCOUT_TOOLS = "WebSearch,WebFetch"
    SCOUT_REFUSED = "Bash,Edit,Write,NotebookEdit,Read,Grep,Glob,Agent"
    # PROVIDER: Claude Code runs in the room's OS sandbox (room.py): only its own binary and libraries, a fresh HOME,
    # and its login. Checked on Claude Code 2.1.319: with a fresh HOME it needs only the login (the token, or the
    # credentials file) and writes its own .claude.json there; no /etc beyond DNS.
    room_sandbox = True

    def room_command(self, model, effort, work, out, tools=True):
        """No settings, hooks, MCP servers or CLAUDE.md files, no session kept; with tools, searching the web and
        reading pages and nothing else; without, none at all. What else would ask is refused unasked."""
        allow = self.SCOUT_TOOLS if tools else ""
        return [self.program, "-p", *(["--model", model] if model else []), *(["--effort", effort] if effort else []),
                "--setting-sources", "", "--strict-mcp-config", "--permission-mode", "dontAsk", "--tools", allow,
                *(["--allowedTools", allow] if tools else []), "--disallowedTools", self.SCOUT_REFUSED,
                "--no-session-persistence", "--output-format", "stream-json", "--verbose"]

    def room_login(self):
        """The long-lived token when the person gave one; else the credentials file Claude Code keeps, read-only."""
        if self.token():
            return {self.TOKEN_ENV: self.token()}, []
        env = {k: os.environ[k] for k in ("ANTHROPIC_API_KEY", self.TOKEN_ENV) if os.environ.get(k)}
        if env:
            return env, []
        folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        creds = folder / ".credentials.json"
        return {}, [(creds, ".claude/.credentials.json")] if creds.is_file() else []

    def room_events(self, event):
        found = []
        if event.get("type") == "assistant":
            for b in (event.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") in ("tool_use", "server_tool_use"):
                    found.append({"tool": b.get("name"), "input": b.get("input")})
        if event.get("type") == "user":                 # what its tools handed back: the links it was given
            for b in (event.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    found.append({"urls": re.findall(r'https?://[^\s<>\[\]"\x27`\\]+', json.dumps(b.get("content")))})
        if event.get("type") == "result":
            for d in event.get("permission_denials") or []:
                found.append({"refused": d.get("tool_name"), "input": d.get("tool_input")})
        return found

    def room_result(self, events, out):
        last = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if last is None:
            return {"text": "", "usage": self.room_spent(events), "error": "no result"}
        if last.get("is_error"):
            return {"text": "", "usage": last.get("usage"), "error": str(last.get("result") or last.get("subtype") or "error")[:300]}
        return {"text": last.get("result") or "", "usage": last.get("usage"), "error": None}

    def room_spent(self, events):
        """PROVIDER: only the result event carries a run's whole usage, and a killed run never sends it. Each reply's
        own usage comes on every part of it: counted once by message id, the latest standing."""
        by_id = {}
        for e in events:
            m = e.get("message") or {}
            if e.get("type") == "assistant" and m.get("usage") and m.get("id"):
                by_id[m["id"]] = m["usage"]
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
        return {k: sum(u.get(k) or 0 for u in by_id.values()) for k in keys} if by_id else None

    def conversation(self, payload):
        """Which conversation a hook ran in, and where it is kept: for a console that must be restarted."""
        return payload.get("session_id"), payload.get("transcript_path")

    def model_name(self, value):
        """The model a value means, by name: an ID or alias; anything else as typed."""
        return dict(self.models).get(value) or self.aliases.get(str(value).lower()) or value

    def turn_text(self, payload, wait=None):
        """What the agent wrote in the turn that just ended, from the Stop hook's payload: every piece of prose
        since the person's last message, and a key naming that turn. PROVIDER: Claude Code hands its Stop hook the
        turn's last words (last_assistant_message) and keeps the rest in its transcript, which it may not have
        written yet as the hook runs: read 0.2 s after those words, a turn read empty, the agent's `colony
        needs-you` came to nothing, and its question never waited on the person. So its last words are taken as
        handed over, the transcript adds what came before them, and a build that hands over none has its transcript
        read again for a moment (TURN_WAIT) while the turn shows no words."""
        import hashlib
        import time
        last, path = (payload.get("last_assistant_message") or "").strip(), payload.get("transcript_path")
        until = time.time() + (TURN_WAIT if wait is None else wait)
        while True:
            key, prose = self._turn(path)
            if prose or last or not (path and Path(path).exists()) or time.time() >= until:
                break
            time.sleep(0.1)
        if last and " ".join(last.split()) not in " ".join(" ".join(prose).split()):
            prose.append(last)                                 # its last words, not in the transcript yet
            key = key or "said-" + hashlib.sha1(last.encode()).hexdigest()[:12]
        return key, "\n\n".join(prose)

    @staticmethod
    def _turn(path):
        """(key, prose) of the transcript's last turn: the uuid of its last words, and each piece of prose since the
        person's last message."""
        if not path or not Path(path).exists():
            return None, []
        prose, key = [], None
        with open(path, "rb") as fh:
            while True:
                line, complete = read_line(fh)
                if line == b"":
                    break
                if line is None:                              # an oversized tool result: keep scanning
                    if not complete:
                        break
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                m = e.get("message") or {}
                content = m.get("content")
                if e.get("type") == "user" and (isinstance(content, str) or any(
                        isinstance(c, dict) and c.get("type") == "text" for c in content or [])):
                    prose, key = [], None                          # the person spoke: a new turn starts
                elif e.get("type") == "assistant" and isinstance(content, list):
                    text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text").strip()
                    if text:
                        prose.append(text)
                        key = e.get("uuid") or key
        return key, prose

    def active_seconds(self, root):
        """Time at work in this folder, all told: Claude Code closes each turn with its length (turn_duration) in
        the transcript. A turn not closed (still running, interrupted, only a /command) counts the time between its
        own lines, leaving out any gap over IDLE_GAP: a session resumed days later, not work. Transcripts only grow,
        so each is read on from where the last look stopped. PROVIDER: reads Claude Code's own transcripts."""
        import re
        from datetime import datetime
        stamp = lambda e: datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
        from .board import workdir
        folder = self.config_home() / "projects" / re.sub(r"[^A-Za-z0-9-]", "-", str(workdir(root).resolve()))
        total = 0.0
        for f in folder.glob("*.jsonl"):
            at, ms, open_, last = self._turns.get(f, (0, 0, 0.0, None))
            size = f.stat().st_size
            if size < at:
                at, ms, open_, last = 0, 0, 0.0, None              # rewritten: read it afresh
            if size > at:
                with f.open("rb") as fh:
                    fh.seek(at)
                    while True:
                        line, complete = read_line(fh, edges=512)
                        if not complete:                         # a line still being written waits
                            break
                        at = fh.tell()
                        if line is None:
                            continue
                        try:
                            if b'"turn_duration"' in line:
                                ms, open_, last = ms + json.loads(line).get("durationMs", 0), 0.0, None
                            elif re.search(rb'"type":\s*"(user|assistant)"', line):
                                found = re.findall(rb'"timestamp":\s*"([^"]+)"', line)   # the line's own is its last
                                t = stamp({"timestamp": found[-1].decode()} if found else json.loads(line))
                                if last is not None and 0 < t - last <= self.IDLE_GAP:
                                    open_ += t - last
                                last = t if last is None else max(last, t)
                        except (ValueError, KeyError):
                            pass
                self._turns[f] = (at, ms, open_, last)
            total += ms / 1000 + open_
        return total

    IDLE_GAP = 60 * 60          # a step can run long (a helper, a long test); a session resumed later is hours or days on
    _turns = {}                                   # transcript -> (bytes read, ms of turns ended, open turn's start, its latest)

    def transcript_steps(self, path, state):
        """PROVIDER: Claude Code's transcript: a reply's usage (input + cache read + cache write) is written on each of
        its parts, counted once by message id; a tool's call (Read, Grep, Glob, Bash) is matched to its result by id."""
        return _read_on(path, state, self._step)

    @staticmethod
    def _step(row, st, out):
        if row.get("cwd") and row["cwd"] != st.get("cwd"):
            st["cwd"] = row["cwd"]
            out.append(("cwd", row["cwd"]))
        m = row.get("message") or {}
        if row.get("type") == "assistant":
            u, mid = m.get("usage"), m.get("id")
            if u and mid and mid not in st.setdefault("seen", []) and m.get("model") != "<synthetic>":
                st["seen"] = (st["seen"] + [mid])[-20:]
                out.append(("call", _stamp_of(row), (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                            + (u.get("cache_creation_input_tokens") or 0)))
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("Read", "Grep", "Glob", "Bash"):
                    i = b.get("input") or {}
                    kind, what = {"Read": ("read", i.get("file_path")), "Bash": ("shell", i.get("command"))}.get(
                        b["name"], ("search", i.get("path") or ""))
                    pending = st.setdefault("pending", {})
                    pending[b.get("id")] = [kind, what or ""]
                    while len(pending) > 50:                  # a call whose result never came
                        pending.pop(next(iter(pending)))
        elif row.get("type") == "user" and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    got = (st.get("pending") or {}).pop(b.get("tool_use_id"), None)
                    if got:
                        out.append(("tool", _stamp_of(row), got[0], got[1], _chars(b.get("content"))))

    def history_text(self, root, limit=200_000):
        """The session's conversation as plain text, for reading and copying on a phone: the person's
        messages, the agent's replies, one line per tool it ran. Claude Code draws in the alternate screen,
        so the terminal keeps no history of its own. PROVIDER: reads the newest transcript Claude Code keeps
        for this folder; None if there is none (the board then shows the screen)."""
        import re
        from .board import workdir
        folder = self.config_home() / "projects" / re.sub(r"[^A-Za-z0-9-]", "-", str(workdir(root).resolve()))
        files = sorted(folder.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
        if not files:
            return None
        # Read from its end, only as far as the text kept reaches: a project at work for days has a transcript of
        # hundreds of MB, and the watcher asks at every look while a screen is short. Read whole, one took the board
        # from 0.5 to 4.6 GB every 15 seconds (Dec 24).
        out, length = [], 0                       # newest first
        for line in _newest_first(files[-1], most=files[-1].stat().st_size):
            try:
                e = json.loads(line.decode(errors="replace"))
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isMeta"):
                continue
            content = (e.get("message") or {}).get("content")
            parts = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
            said = []
            for c in parts:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and c.get("text", "").strip() and not c["text"].startswith("<"):
                    said.append(("❯ " if e.get("type") == "user" else "") + c["text"].strip())
                elif c.get("type") == "tool_use":
                    arg = next((str(v) for v in (c.get("input") or {}).values() if isinstance(v, str)), "")
                    said.append(f"● {c.get('name')}({arg.splitlines()[0][:100] if arg else ''})")
            out += reversed(said)
            length += sum(len(x) + 2 for x in said)
            if length >= limit + 2:
                break
        text = "\n\n".join(reversed(out))
        return text[-limit:] if text else None

    # What Claude Code says when the network, not the work, ended a request its retries gave up on: the connection
    # errors it names, and a reply cut off mid-stream. A usage limit, a sign-in, a refusal or a server error is none.
    NETWORK = re.compile(
        r"Can't reach the API server|No internet route|Connection (?:dropped|refused|error|lost|closed before)|"
        r"Connection to the API was lost|Unable to connect to API(?!: SSL)|timed out|No response from (?:the )?API|"
        r"The response stopped arriving|Part of the response never arrived|socket hang up|fetch failed|"
        r"\b(?:ECONNRESET|ECONNREFUSED|ECONNABORTED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|ENETUNREACH|ENETDOWN|EHOSTUNREACH|EPIPE)\b")
    # A background helper's report that it stopped, as Claude Code hands it to the agent.
    LOST = re.compile(r"<task-id>(?P<id>[^<]+)</task-id>.*?<status>failed</status>\s*"
                      r"<summary>Agent \"(?P<name>.*?)\" failed: (?P<error>.*?)</summary>", re.S)
    api_host = "api.anthropic.com"

    def network_stop(self, path):
        """What a network drop stopped in this session, if its last turn ended on one (see the list at the top).
        Claude Code retries a request for about six minutes, then gives up: each helper is reported to the agent as
        failed ("Agent terminated early due to an API error: API Error: Can't reach the API server ..."), and the
        agent's own turn ends on that error, as does each turn those reports start while the network is still
        down. Read back from the transcript's end only as far as the agent's last real reply. PROVIDER: reads
        Claude Code's own transcript."""
        stop, helpers = None, []
        for line in _newest_first(path):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            content = (e.get("message") or {}).get("content")
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            if e.get("type") == "assistant":
                if not e.get("isApiErrorMessage"):
                    return dict(stop, helpers=helpers[::-1], ok_at=_stamp(e)) if stop else None   # it replied since
                if stop is None:
                    if not self.NETWORK.search(text):
                        return None                # its last turn ended on something else: a limit, a sign-in
                    stop = {"key": e.get("uuid") or e.get("timestamp"), "at": _stamp(e),
                            "error": text.removeprefix("API Error: ").strip()}
            elif e.get("type") == "user" and text.strip():
                if stop is None:
                    return None                    # a turn began after its last reply: under way, or just typed
                m = self.LOST.search(text)
                if m and "API Error" in m["error"] and self.NETWORK.search(m["error"]):
                    helpers.append({"key": f"{m['id']}@{e.get('timestamp')}", "id": m["id"], "name": m["name"],
                                    "at": _stamp(e), "error": m["error"]})
        return dict(stop, helpers=helpers[::-1], ok_at=0.0) if stop else None

    def own_defaults(self):
        """What Claude Code uses when colony names nothing: its own settings file, where the person may have
        pinned a model or effort. None where it's left to Claude Code, which picks by plan and version and
        records the choice nowhere stable."""
        path = self.config_home() / "settings.json"
        try:
            s = json.loads(path.read_text())
        except (OSError, ValueError):
            s = {}
        return {"model": s.get("model") or None, "effort": s.get("effortLevel") or None}

    def wired(self, root, private=False):
        claude_md = root / ("CLAUDE.local.md" if private else "CLAUDE.md")
        settings = root / ".claude" / ("settings.local.json" if private else "settings.json")
        hooks = json.dumps(json.loads(settings.read_text()).get("hooks", {})) if settings.exists() else ""
        return ("## This project is part of a colony" in (claude_md.read_text() if claude_md.exists() else "")
                and all(h['command'] in hooks for entries in hook_entries(self).values() for e in entries for h in e['hooks']))

    def mail_problem(self, text, *, stopped=False):
        # PROVIDER: Claude Code's API-error/usage rows, before its current input box. Unmarked errors only count
        # when the caller verified that this console ended; ordinary assistant prose and drafts never count.
        marker = r"\s*⎿\s*"
        if stopped:
            marker = r"(?:\s*⎿\s*)?"
        diagnostic = _mail_diagnostic(text, r"^\s*❯(?!\s*\d+\.)|^>\s*$",
                                      marker + r"(?P<error>API Error: .+|You've hit your .+|Login expired.*|Not logged in.*)",
                                      r"^\s*●\s", stopped)
        problem = _mail_reason(self, diagnostic)
        if problem:
            return problem
        # PROVIDER: the signed-out footer is below the actual input box, never assistant prose above it.
        lines = text.splitlines()
        box = self._box(lines)
        if box is not None and any(re.fullmatch(r"\s*Not logged in\s*[·•]\s*Please run /login\s*", line, re.I)
                                   for line in lines[box + 1:]):
            return {'code': 'authentication', 'reason': 'Claude Code is signed out.'}
        return None

    def classify(self, screen):
        """Claude Code shows "esc to interrupt" while it works and a numbered choice when it asks permission;
        anything else is waiting for the person to type. On a narrow window (a phone attached) the status line
        is cut short, so its spinner counts too: "✻ Calculating…" while working, "✻ Worked for 3s" once done.
        Its spinner lines stay in the transcript once passed ("✻ Waiting for 2 background agents to finish"), so
        with the box on screen only the live one counts: the last unindented line above it. "esc to interrupt" counts
        where it draws it, on a spinner line at the left edge or in the footer under the box: a command or a reply in
        the transcript can hold the words (a look at another console's screen), and read as work it kept a turn that
        had ended looking busy (Codex, Dec 3: 13 hours, its mail held)."""
        lines = screen.splitlines()
        box = self._box(lines)
        low = "\n".join(self._menu_lines(lines, box)).lower()
        if re.search(r"^\s*(?:❯\s+\d+\.|enter to (?:confirm|select)\b)", low, re.M):
            return "needs you"                     # a live menu can leave a working line visible above it
        live = screen
        if box is not None:
            above = [l for l in lines[:box - 1] if l.strip() and not l[:1].isspace()]
            live = above[-1] if above else ""
        if "esc to interrupt" in low or self._interrupt_line(screen) or re.search(r"^\s*[✻✶✳✢✽·*+] \S[^\n]*?…", live, re.M) \
                or re.search(r"waiting for \d+ background", live.lower()):     # its background agents are still at work
            return "working"
        if any(k in low for k in ("do you want", "trust this folder", "yes, proceed")):
            return "needs you"
        return "idle"

    def resting(self, screen):
        """Its turn ended with helpers still at work: "✻ Waiting for 2 background agents to finish", the live line over
        its box, and nothing working. A message typed then is taken at once, as each helper's report is (Nov 28: a
        lead that waited hours on its helpers was never refreshed, and the report that woke it wrote its whole
        conversation back to the cache). PROVIDER: Claude Code's end-of-turn line."""
        import re
        lines = screen.splitlines()
        box = self._box(lines)
        if box is None or "esc to interrupt" in "\n".join(self._menu_lines(lines, box)).lower():
            return False
        above = [l for l in lines[:box - 1] if l.strip() and not l[:1].isspace()]
        return bool(above) and not self._interrupt_line(screen) \
            and bool(re.search(r"waiting for \d+ background", above[-1].lower()))

    @staticmethod
    def _interrupt_line(screen):
        """Its own spinner line saying it can be interrupted: at the left edge, never a transcript's indented copy."""
        import re
        return bool(re.search(r"^[✻✶✳✢✽·*+] [^\n]*esc to interrupt", screen, re.M | re.I))

    def busy(self, root, name):
        """A turn can end with work still at work: a command it put in the background, which Claude Code runs through
        its shell snapshot, or a helper agent, which its footer counts under the box ("· 1 shell", "· 2 agents") or
        lists there in a row of its own."""
        import re
        import subprocess
        from . import console
        pane = subprocess.run(["tmux", "display", "-p", "-t", name, "#{pane_pid}"], capture_output=True, text=True).stdout.strip()
        for pid in console._descendants(int(pane)) if pane.isdigit() else []:
            try:
                cmd = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace")
            except OSError:
                continue
            if "/shell-snapshots/snapshot-" in cmd:
                return "a command it started is still running"
        lines = console.screen(name).splitlines()
        box = self._box(lines)
        foot = "\n".join(lines[box + 1:]) if box is not None else ""
        m = re.search(r"\b(\d+) (?:background )?(agents?|tasks?|shells?|monitors?)\b", foot)
        if m:
            return f"{m.group(1)} {m.group(2)} still at work"
        # a helper's own row under the box ("◯ colony-routine  waiting on 2 shells · …", beside "● main"): the footer
        # no longer counts agents, and a helper thinking between its commands has no shell running (a project's
        # helper, two hours into a build, was cut off by a reload in such a gap, Nov 23)
        helping = [h.group(1) for l in (lines[box + 1:] if box is not None else [])
                   if (h := re.match(r"^\s*[●○◯◉]\s+([\w.:-]+)", l)) and h.group(1) != "main"]
        return f"{len(helping)} helper{'s' if len(helping) > 1 else ''} still at work" if helping else None

    def commands(self, pane):
        from . import lingering
        return lingering.claude_commands(pane)

    def assignments(self, root, name, commands):
        """PROVIDER: Claude Code cuts a helper's row to the console's width ("waiting on 4 shells · R3…"), and marks a
        helper finished while commands it left in the background still run and will wake it. So a helper counts while
        its own record is unfinished in this console, or its transcript started a command that still runs: the reply
        that put it there names its output file, tasks/ID.output."""
        from . import jobs
        live, records = self._helper_records(root, name, commands)
        found = []
        for f, meta, wrote in records:
            if meta.get("finished"):
                ids = [i for i, at in live.items() if wrote >= at]      # it was told of the command after it started
                if not ids:
                    continue
                text = f.read_bytes()
                if not any(i in text for i in ids):
                    continue
            words = meta.get("description") or ""
            if not jobs.ITEM.search(words.replace("_", " ")):
                words += " " + " ".join(jobs.claude_brief_items(f))
            found.append(words)
        return found

    def starters(self, root, name, commands, snap, now):
        """PROVIDER: Claude Code's helpers' own records. One is at work while its record is unfinished and its
        transcript still grows (none waits hours on a single step), or while its row under the box says more than what
        it left running ("waiting on 1 shell"). The reply that put a command in the background says where its output
        is written, tasks/ID.output: the transcript holding that reply is its starter's."""
        import re
        from . import chat, lingering
        if any(not re.match(r"waiting on \d+ ", h["what"]) for h in chat.helpers(snap)):
            return None
        live, records = self._helper_records(root, name, commands)
        if any(not meta.get("finished") and now - wrote < lingering.QUIET for _, meta, wrote in records):
            return None
        found = {}
        for f, meta, wrote in records:
            text = f.read_bytes() if any(wrote >= at for at in live.values()) else b""
            for c in commands:
                out = Path(c["out"] or "")
                if out.parent.name == "tasks" and re.search(rb"written to: [^\s\"]*tasks/" + re.escape(out.name.encode()), text):
                    found[c["pid"]] = {"what": meta.get("description") or "", "name": meta.get("agentType") or "helper",
                                       "ended": wrote if meta.get("finished") else None, "record": str(f)}
        return found

    def _helper_records(self, root, name, commands):
        """The output files of the commands that run, {tasks/ID.output: since when}, and this console's helpers,
        [(transcript, its record, last written)]."""
        from . import context, jobs, lingering
        s = context.session(root)
        folders = {Path(s["path"]).with_suffix("")} if s and s.get("path") else set()
        live = {}
        for c in commands:
            out = Path(c["out"] or "")
            if out.parent.name == "tasks":
                live[f"tasks/{out.name}".encode()] = lingering._since(c["start"])
                folders.update(f.parent / out.parent.parent.name for f in tuple(folders))
        pane = lingering._pane(name)
        born = lingering._stat(pane) if pane else None
        born = lingering._since(born[0]) if born else 0
        records = []
        for f in (f for d in folders for f in d.glob("subagents/agent-*.jsonl")):
            wrote = f.stat().st_mtime
            if wrote >= born:             # else an earlier console's: it ended with it, whatever its record says
                records.append((f, jobs._claude_meta(f), wrote))
        return live, records

    def background(self, path):
        from . import chat
        return chat.background(path)

    def catalog_freshness(self, now):
        from . import catalog_freshness
        return catalog_freshness.claude(self, now)

    def events(self, path):
        from . import chat
        return chat.claude_events(path)

    def contexts(self, path):
        from . import chat
        return chat.claude_contexts(path)

    def elapsed(self, screen):
        """The timer on its live spinner line: "✶ Flowing… (3m 12s · ↓ 1.7k tokens)" gives "3m 12s"."""
        import re
        lines = screen.splitlines()
        box = self._box(lines)
        if box is None:
            return None
        above = [l for l in lines[:box - 1] if l.strip() and not l[:1].isspace()]
        m = re.match(r"\s*[✻✶✳✢✽·*+] \S[^\n]*?… \(((?:\d+h )?(?:\d+m )?\d+s)\b", above[-1] if above else "")
        return m.group(1) if m else None

    @staticmethod
    def _box(lines):
        """The line its typing box starts on (`❯` just under a rule), or None while a choice has taken its place.
        A draft taller than the box scrolls inside it (a narrow console, the person's phone attached): the rule over
        it then counts the rows above ("─── ↑ 10 more ───", Claude Code 2.1.329), the `❯` row among them, and the box
        starts on the row under that rule (2026-11-20: unseen, the box read as a console still starting, colony
        pressed no Enter on the person's message it had typed there, and every send after it was refused).
        A choice's highlighted option ("❯ 1. Yes") is no box; the box's own `❯` is followed by a no-break space, so
        what is typed there is the box's whatever it starts with (2026-11-23: the person's "11.9", read as an option,
        sat in the box unsent, and their next message waited behind it)."""
        import re
        # a rule is a line of ─ (Claude Code may label it with the session's name: "──── Holo-emitter ─")
        rule = lambda l: bool(re.match(r"^\s*[─━]{4,}", l)) and l.count("─") + l.count("━") >= len(l.strip()) / 2
        return next((i for i in range(len(lines) - 1, 0, -1)
                     if (re.match(r"^\s*❯\u00a0", lines[i]) or re.match(r"^\s*❯(?!\s*\d+\.\s)", lines[i]))
                     and rule(lines[i - 1])
                     or re.match(r"^\s*[─━]{2,}\s*↑\s*\d+\s+more\s*[─━]{4,}", lines[i - 1]) and lines[i].strip()), None)

    @staticmethod
    def _menu_lines(lines, box):
        """A modal replaces the composer or appears below its lower rule. Its history and draft can't be options."""
        if box is None:
            return lines
        end = next((i for i in range(box + 1, len(lines)) if re.match(r"^\s*[─━]{4,}", lines[i])), len(lines))
        below = lines[end + 1:]
        footer = below if end < len(lines) else lines[box + 1:]
        if not re.match(r"^\s*❯\u00a0", lines[box]) and not any(l.lstrip().startswith("❯") for l in below) \
                and any(re.match(r"^\s*Enter to (?:confirm|select)\b", l, re.I) for l in footer):
            return lines[box - 1:]                        # an unnumbered choice can sit immediately under a rule
        return below

    def draft(self, screen):
        """What is typed in its box and not yet sent, read off a screen captured with its styles (tmux -e); ""
        when the box is empty (the greyed hint a fresh session shows there is dim, not a draft); None with no box."""
        import re
        plain = lambda l: re.sub(r"\x1b\[[0-9;]*m", "", l)
        lines = screen.splitlines()
        box = self._box([plain(l) for l in lines])
        if box is None:
            return None
        out = []
        for l in lines[box:]:
            if out and re.match(r"^\s*[─━]{3,}", plain(l)):
                break                                                    # the rule under the box ("─── ↓ 3 more ─" too)
            out.append(self._typed(l))
        return "\n".join(out).strip().lstrip("❯").strip()

    @staticmethod
    def _typed(line):
        """A styled line's text without what is dim: the greyed hint, not typed. The hint's first letter can sit under
        the cursor's block (reverse video, then "0;2" for the rest: Claude Code 2.1.330), so a block of one character
        just before dim text goes with it; read as a draft, it held a new project's first note back for good."""
        import re
        parts, dim, block, at = [], False, False, 0
        for m in re.finditer(r"\x1b\[([0-9;]*)m", line):
            parts.append((line[at:m.start()], dim, block))
            at, codes, k = m.end(), [int(c or 0) for c in m.group(1).split(";")], 0
            while k < len(codes):
                c = codes[k]
                if c in (38, 48, 58):                                    # a colour's own numbers are not styles
                    k += 4 if codes[k + 1:k + 2] == [2] else 2
                elif c == 0:
                    dim = block = False
                elif c in (2, 22):
                    dim = c == 2
                elif c in (7, 27):
                    block = c == 7
                k += 1
        parts.append((line[at:], dim, block))
        parts = [x for x in parts if x[0]]
        return "".join(text for k, (text, dim, block) in enumerate(parts)
                       if not dim and not (block and len(text) == 1 and k + 1 < len(parts) and parts[k + 1][1]))

    def activity(self, screen):
        """What the session is doing, as Claude Code shows it: its spinner line ("✻ Waiting for 4 background
        agents to finish", "✻ Worked for 3s"), its background agents with their time and tokens, and its footer
        ("· 2 shells"), which those agents' rows can push off the last lines."""
        import re
        line, agents, lines = None, [], screen.splitlines()
        box = self._box(lines)
        for l in lines:
            if m := re.match(r"^\s*[✻✶✳✢✽·*+]\s+(\S.*?)\s*$", l):
                line = m.group(1)
            elif m := re.match(r"^\s*([●○◯◉])\s+([\w.:-]+)(?:\s{2,}(\S.*?))?\s*$", l):
                agents.append({"name": m.group(2), "detail": m.group(3) or "", "current": m.group(1) in "●◉"})
        foot = " ".join(l.strip() for l in lines[box + 1:] if "·" in l) if box is not None else ""
        return {"line": line, "agents": agents if len(agents) > 1 else [], "foot": foot}

    def choice(self, screen):
        """The choice on screen, if any: (question lines, options, index of the highlighted one). Claude Code
        draws a choice as a column of options, the highlighted one marked `❯`, under its question."""
        import re
        lines, mark = screen.splitlines(), self.mark
        if mark == "❯":
            lines = self._menu_lines(lines, self._box(lines))
        # the choice on screen is the lowest one, and a numbered option beats an earlier prompt in the history
        marked = [i for i, l in enumerate(lines) if re.match(rf"^\s*{mark}\s+\S", l)]
        cur = next((i for i in reversed(marked) if re.match(rf"^\s*{mark} \d+\.", lines[i])), marked[-1] if marked else None)
        if cur is None:
            return None
        col = lines[cur].index(mark) + 2
        if re.match(rf"^\s*{mark}\s+Submit\s*$", lines[cur]):          # a multi-select's Submit, highlighted once ticked:
            cur = next((k for k in range(cur - 1, max(-1, cur - 30), -1) if re.match(r"^\s*\d+\.", lines[k])), cur)
            col = len(lines[cur]) - len(lines[cur].lstrip()) if cur != marked[-1] else col   # its options are read from above it
        numbered = re.match(r"\d+\.", lines[cur][col:])      # then only numbered lines are options
        row = lambda l: len(l) > col and l[col] != " " and l[:col].strip() in ("", mark)
        is_option = lambda l: row(l) and (not numbered or re.match(r"\d+\.", l[col:]))
        i = cur
        while i > 0 and (is_option(lines[i - 1]) or lines[i - 1][:col + 1].strip() == ""):
            i -= 1                                                       # up to the first option
        block = []
        for k, l in enumerate(lines[i:], i):
            # a multi-select's Submit is an unnumbered row among the numbered ones, or set in just under them
            if is_option(l) or (row(l) and any(is_option(x) for x in lines[k + 1:k + 4])) \
                    or (block and re.match(rf"^\s*(?:{mark}\s+)?Submit\s*$", l)):
                block.append(l)
            elif l[:col + 1].strip():                                    # shallower text: the list has ended
                break
        if len(block) < 2:
            return None                                                  # the input prompt, not a choice
        def label(l):
            text = re.sub(r"^\d+\.\s*", "", l[col:].strip())
            box = re.match(r"\[([ ✔✓xX])\]\s*", text)                  # a multi-select's checkbox, ticked or not
            return ("☑ " if box.group(1).strip() else "☐ ") + text[box.end():] if box else text
        # its question, up to the rule the menu opens with: not its tabs ("←  ☐ Fruit  ✔ Submit  →"), its header chip,
        # nor what was on screen above it
        question = []
        for l in reversed(lines[max(0, i - 8):i]):
            if re.match(r"^\s*[─━═]{3,}", l):
                break
            if l.strip() and not re.match(r"^\s*←.*→\s*$", l) and not re.match(r"^\s*[☐☒]\s+\S[^.?!]{0,30}$", l):
                question.insert(0, l.strip())
        here = next(k for k, l in enumerate(block) if l.lstrip().startswith(mark))
        return question[-4:], [label(l) for l in block], here

    def choose(self, screen, text):
        """The keys that pick the on-screen option containing `text`: arrows to it, then Enter; or None."""
        found = self.choice(screen)
        if not found:
            return None
        _, options, here = found
        want = text.lower().strip().lstrip("☐☑ ")             # an option by its words, ticked or not
        hit = next((k for k, o in enumerate(options) if want in o.lower()), None)
        if hit is None:
            return None
        return (["Down"] * (hit - here) if hit > here else ["Up"] * (here - hit)) + ["Enter"]

    PICKER = "s to use this session only"         # its /model picker's footer: `s` sets the model for the session alone

    def session_model(self, name, label, polls=25):
        """PROVIDER: its /model picker, by its `s` (this session only). `/model <name>` typed whole would save the model
        as the person's default in its settings, so it is never typed; nor is a digit or Enter in the picker (Enter
        saves the default too). Arrows to the row whose name is `label`, `s`, and Enter only on its "Switch model?"
        question (asked while the conversation is cached for the current model). Anything unexpected: Escape while
        the picker or its question is up, never otherwise (an Escape on a turn a task's notice began would interrupt
        it), colony's own word taken back out of the box, False. Nothing is pressed once a turn has begun."""
        import re
        import subprocess
        import time
        from . import console

        def look(done):
            for _ in range(polls):
                time.sleep(0.2)
                found = done(console.screen(name))
                if found:
                    return found
            return None

        def rows(text):
            """The picker's numbered rows, from its title to its footer (a numbered list in the conversation above
            is not it): (name, under the cursor, the current one)."""
            lines, out = text.splitlines(), []
            top = max((i for i, l in enumerate(lines) if "Select model" in l), default=None)
            end = next((i for i, l in enumerate(lines) if self.PICKER in l and top is not None and i > top), None)
            for l in lines[top:end] if end is not None else []:
                m = re.match(r"^\s*(❯)?\s*\d+\.\s+(.+?)(?:\s{2,}|\s*$)", l)
                if m:
                    out.append((m.group(2).replace("✔", "").strip(), bool(m.group(1)), "✔" in m.group(2)))
            return out

        def set_to(text):
            said = re.findall(r"Set model to (.+?) for this session only", text)
            return bool(said) and said[-1].strip() == label

        pressed = []                                                    # `s`, once pressed

        def give_up():
            # Escape only while the picker or its question is up: on a turn it interrupts, and twice on an empty box
            # opens its rewind. The look is the whole screen, so either phrase quoted in the conversation above reads
            # as the picker still up (not seen live, Nov 30)
            for _ in range(3):
                if not re.search(rf"{re.escape(self.PICKER)}|Switch model\?", console.screen(name)):
                    break
                console.press(name, ["Escape"])
                time.sleep(0.3)
            left = console.draft(name)
            if left == "/model" or (pressed and left == "s"):           # its own word left in the box: taken out
                console.press(name, ["C-u"])
            return False

        console.unscroll(name)
        subprocess.run(["tmux", "send-keys", "-t", name, "-l", "/model"], check=True)
        time.sleep(self.enter_after)
        left = console.draft(name)
        if left != "/model" or self.classify(console.screen(name)) == "working":
            if left == "/model":                                        # a turn began (a task's notice): its Enter
                console.press(name, ["C-u"])                            # would queue /model; the word comes out
            return False
        console.press(name, ["Enter"])                                  # runs the command: the picker, nothing saved
        screen = look(lambda s: s if "Select model" in s and self.PICKER in s else None)
        if not screen:
            return give_up()
        listed = rows(screen)
        hit = [i for i, r in enumerate(listed) if r[0] == label] \
            or [i for i, r in enumerate(listed) if r[0].startswith(label + " ")]    # a narrow window: one space
        here = [i for i, r in enumerate(listed) if r[1]]
        if len(hit) != 1 or len(here) != 1:
            return give_up()
        if listed[hit[0]][2]:                                           # it runs on it already
            console.press(name, ["Escape"])
            return True
        steps = hit[0] - here[0]
        console.press(name, ["Down"] * steps if steps > 0 else ["Up"] * -steps)
        at = lambda s: [i for i, r in enumerate(rows(s)) if r[1]] if self.PICKER in s else []
        if not look(lambda s: at(s) == hit):                            # the cursor on its row, before `s`
            return give_up()
        console.press(name, ["s"])
        pressed.append("s")
        asked = look(lambda s: "set" if set_to(s) and self.PICKER not in s and "Switch model?" not in s
                     else "ask" if "Switch model?" in s else None)
        if asked == "ask":
            screen = console.screen(name)
            if not re.search(rf"❯\s*1\.\s*Yes, switch to {re.escape(label)}\s*$", screen, re.M):
                return give_up()
            console.press(name, ["Enter"])                              # its question's Yes, not the picker's Enter
            asked = look(lambda s: "set" if set_to(s) and "Switch model?" not in s else None)
        return asked == "set" or give_up()

class Codex(Provider):
    """OpenAI's Codex CLI: AGENTS.md and lifecycle hooks (Codex 0.154).
    Hooks travel with the console command and need review in /hooks before Codex runs them.
    See https://developers.openai.com/codex/hooks for the payload and output contracts."""

    def metered_turns(self, path, effort=None, model=None):
        from . import turn_usage
        return turn_usage.codex(path, effort, model)

    def finished_turn_start(self, payload):
        from . import turn_usage
        return turn_usage.codex_start(Path(payload["transcript_path"]), payload.get("turn_id"))
    label = "Codex"
    accent = "#10A37F"
    program, site = "codex", "https://developers.openai.com/codex"
    reports_cost = False                      # codex exec reports tokens, not dollars
    can = {"pictures": ("make a picture with an image model", "one made and saved from codex exec, 2026-12-24"),
           "reddit": ("search Reddit and read its threads",
                      "threads found and one opened, 2026-12-24; Reddit refuses Claude's search and fetch")}
    aliases = {}
    efforts = ["low", "medium", "high", "xhigh", "max", ("ultra", "Ultra — delegates to subagents")]
    efforts_for = {"gpt-5.5": efforts[:4], "gpt-5.6-luna": efforts[:5], "gpt-6-luna": efforts[:5]}

    @staticmethod
    def config_home():
        import os
        return Path(os.environ.get("COLONY_CODEX_SOURCE_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex")

    def transcripts(self, root):
        """PROVIDER: Codex keeps each session as a dated file; a project's own home holds only its sessions, the
        person's home everyone's, told apart by the folder its first record names."""
        from . import board, codex_remote
        own = codex_remote.home_for(root) / 'sessions'
        here, out = (None if own.is_dir() else str(board.workdir(root))), []
        for f in (own if here is None else self.config_home() / 'sessions').glob('*/*/*/*.jsonl'):
            try:
                with f.open() as handle:
                    meta = json.loads(handle.readline(1 << 20)).get('payload') or {}
            except (OSError, ValueError):
                continue
            if (here is None or meta.get('cwd') == here) and self.own_session(meta):
                out.append(f)
        return sorted(out, key=lambda f: f.stat().st_mtime)

    _cwds = {}                          # a session file's folder, by its path: read once (kept, R209)

    def kept(self, roots):
        """PROVIDER: Codex keeps each session as a dated file: each to the project whose folder holds the one its
        first record names, helpers' and one-shot runs' too (they are the project's disk); a project's own Codex home
        is all its own."""
        from . import board, codex_remote
        folders = sorted(((str(board.workdir(r)), r) for r in roots), key=lambda x: -len(x[0]))
        out = {}
        for r in roots:
            if (own := codex_remote.home_for(r)).is_dir():
                out.setdefault(r, []).append(own)
        for f in (self.config_home() / 'sessions').glob('*/*/*/*.jsonl'):
            if str(f) not in self._cwds:
                try:
                    with f.open() as handle:
                        self._cwds[str(f)] = (json.loads(handle.readline(1 << 20)).get('payload') or {}).get('cwd') or ''
                except (OSError, ValueError):
                    continue
            cwd = self._cwds[str(f)]
            r = next((r for d, r in folders if cwd == d or cwd.startswith(d + '/')), None)
            if r is not None:
                out.setdefault(r, []).append(f)
        return out

    @staticmethod
    def own_session(meta):
        """PROVIDER: whether a session, by its first record, is a conversation of the folder's agent, not a one-shot
        `codex exec` (a helper, a consult, a title, research), a helper thread an agent spawned, or a call another
        program's agent made into Codex (Claude Code's own client): on Nov 19, 263 of one project's 310 sessions."""
        source = meta.get('source')
        return (source != 'exec' and not (isinstance(source, dict) and 'subagent' in source)
                and meta.get('originator') != 'Claude Code')

    def conversation_file(self, path):
        try:
            with open(path) as handle:
                meta = json.loads(handle.readline(1 << 20)).get('payload') or {}
        except (OSError, ValueError):
            return True                                   # unreadable now: what was recorded of it stays
        return self.own_session(meta)

    # PROVIDER: what Codex sends as a user message that is its setup, not anyone's words
    SETUP = ('<environment_context>', '<user_instructions>', '<permissions', '# AGENTS.md', '<turn_aborted>')

    def history_events(self, record):
        """PROVIDER: Codex records a compaction as one compacted record (its summary in message, or the last user
        message of the history it kept); messages and tool calls as response items."""
        kind, p = record.get('type'), record.get('payload') or {}
        if kind == 'compacted':
            # A summary the compaction left readable: its message, or (in older versions) the user message that
            # ends the history it kept. A newer one ends with its own encrypted compaction item instead (all 84 on
            # this machine on Nov 19), and its last user message is only the latest thing said, not a summary.
            last = (p.get('replacement_history') or [{}])[-1]
            said = p.get('message') or (self._said(last) if last.get('type') == 'message' and last.get('role') == 'user'
                                        else '')
            return [('boundary', '')] + ([('summary', said)] if said.strip() else [])
        if kind != 'response_item':
            return []
        if p.get('type') == 'message' and p.get('role') in ('user', 'assistant'):
            text = self._said(p).strip()
            if text and not text.startswith(self.SETUP):
                return [('message' if p['role'] == 'user' else 'reply', text)]
        elif p.get('type') in ('function_call', 'custom_tool_call'):
            try:
                args = json.loads(p.get('arguments') or '{}') if p.get('type') == 'function_call' else {'cmd': p.get('input')}
            except ValueError:
                args = {}
            cmd = args.get('cmd') or args.get('command') or ''
            line = (' '.join(cmd) if isinstance(cmd, list) else str(cmd)).strip().splitlines()[:1]
            return [('ran', line[0][:200])] if line else []
        return []

    @staticmethod
    def _said(message):
        return '\n'.join(c.get('text', '') for c in message.get('content') or []
                         if isinstance(c, dict) and c.get('type') in ('input_text', 'output_text', 'text'))

    def gather(self, root, dest):
        """PROVIDER: Codex follows linked sessions and SQLite databases in its owned home."""
        from . import codex_history
        return codex_history.gather(root, dest)

    def repoint_history(self, old, new):
        """PROVIDER: Codex's indexed cwd, rollout paths and persisted runtime settings."""
        from . import codex_history
        return codex_history.repoint(old, new)

    @staticmethod
    def retarget_history(home, pairs, backup=None):
        """PROVIDER: a colony-owned Codex home whose project folders and own place moved together (an unpack under
        another home folder): every recorded path follows. A native writer still open is refused as ValueError."""
        from . import codex_history, codex_transfer
        try:
            return codex_history.retarget(home, pairs, backup=backup)
        except codex_transfer.TransferError as err:
            raise ValueError(str(err)) from err

    @staticmethod
    def rehome_history(home, old_home, backup=None):
        """PROVIDER: a colony-owned Codex home moved whole records its own place; its paths follow it. A native
        writer still open is refused as ValueError, which pauses the change-over to be resumed."""
        from . import codex_history, codex_transfer
        try:
            return codex_history.rehome(home, old_home, backup=backup)
        except codex_transfer.TransferError as err:
            raise ValueError(str(err)) from err

    def verify_history(self, root):
        """PROVIDER: verify Codex's own index and rollout without spending a turn."""
        from . import codex_history
        return codex_history.verify(root)

    def version(self):
        return _run([self.program, "--version"])

    def catalog(self):
        return self.discover()

    # PROVIDER: Codex's detached app-server and native Remote Control repair connection.
    @staticmethod
    def copied_repair_sign_ins(home):
        """PROVIDER: real Codex sign-ins in repair homes must stay on the machine during a layout change."""
        return [p for p in (Path(home) / "repair").glob("*/auth.json") if not p.is_symlink()]

    def repair_keeps(self, home):
        from . import codex_remote as r
        if not r.alive(home):
            return set()
        return {int(r.read_json(home / 'colony-daemon.json')['pid'])}

    def repair_status(self, home, timeout=3):
        import time
        from . import codex_remote as r
        from .codex_rpc import Client
        if not r.alive(home):
            return dict(state='offline', paired=False)
        deadline = time.monotonic() + timeout
        with Client(r.socket_for(home), timeout=timeout) as client:
            client.timeout = max(.01, deadline - time.monotonic())
            status = client.call('remoteControl/status/read')
            connected = status.get('status') == 'connected'
            environment = status.get('environmentId')
            client.timeout = max(.01, deadline - time.monotonic())
            paired = bool(connected and environment and client.call(
                'remoteControl/client/list', {'environmentId': environment}).get('data'))
        state = ('ready' if paired else 'unpaired' if connected and environment else
                 'connecting' if status.get('status') == 'connecting' else 'offline')
        return dict(state=state, paired=paired, server=status.get('serverName') or '')

    def repair_start(self, home, settings):
        import time
        from . import board, codex_remote as r
        from .codex_rpc import Client
        started = not r.alive(home)
        if started:
            version = self.version()
            if not r.supported_version(version):
                # A Codex colony hasn't checked yet: the repair connection wants it, so check it now (in the
                # background, no tokens) and say so; it starts at a later refresh once the check passes.
                if r.needs_check(version):
                    r.start_check()
                    if r.checking():
                        return dict(state='checking', paired=False)
                return dict(state='unavailable', paired=False)
            source = self.config_home().resolve()
            if not (source / 'auth.json').is_file():
                return dict(state='needs-signin', paired=False)
            r.prepare_home(SOURCE, home, source)
            # Keep the canonical auth symlink, never clone rotating refresh credentials. Project hooks,
            # instructions and goals must not turn an installation repair host into an engaged project.
            for name in ('AGENTS.md', 'AGENTS.override.md', 'agents', 'rules'):
                path = home / name
                if path.is_symlink():
                    path.unlink()
            def clean(value):
                if isinstance(value, dict):
                    return {k: clean(v) for k, v in value.items()
                            if k not in ('hooks', 'notify', 'developer_instructions', 'model_instructions_file')
                            and 'goal' not in k.lower()}
                if isinstance(value, list):
                    return [clean(v) for v in value]
                return value
            inherited = clean(r.user_config(home))
            text = '\n'.join(json.dumps(k) + '=' + r.toml(v) for k, v in inherited.items()) + '\n'
            (home / 'config.toml').write_text(text)
            permission = settings.get('permissions') or 'ask'
            config = {'features.hooks': False, 'features.goals': False, 'project_doc_max_bytes': 0,
                      'check_for_update_on_startup': False, 'sqlite_home': str(home), 'notify': [],
                      'approval_policy': 'never' if permission in ('all', 'edits') else 'on-request',
                      'sandbox_mode': {'all': 'danger-full-access', 'plan': 'read-only'}.get(permission, 'workspace-write'),
                      'sandbox_workspace_write.writable_roots': [str(SOURCE), str(board.home())],
                      'developer_instructions': (
                          'You maintain this Colony installation when its owner asks. '
                          f'Colony source: {SOURCE}. Board home: {board.home()}. '
                          'Work on the repair the owner requests. Run the relevant tests before colony restart. '
                          'Do not start project goals, hooks, continuation, or roadmap work automatically.')}
            # start() owns the detached lifecycle; closing the RPC transport never stops its daemon.
            with r.start(root=SOURCE, home=home, source=source, config=config, cwd=SOURCE, project=False):
                pass
        with Client(r.socket_for(home), timeout=3) as client:
            remote = client.call('remoteControl/status/read')
            if remote.get('status') not in ('connected', 'connecting'):
                client.call('remoteControl/enable')
        deadline = time.monotonic() + 8
        status = self.repair_status(home)
        while started and status.get('state') == 'connecting' and time.monotonic() < deadline:
            time.sleep(.25)
            status = self.repair_status(home, timeout=min(1, max(.1, deadline - time.monotonic())))
        return status

    def repair_pair(self, home, manual_code=None):
        import time
        from . import codex_remote as r
        from .codex_rpc import Client
        if not r.alive(home):
            raise RuntimeError('The repair connection is not running. Enable it and try again.')
        with Client(r.socket_for(home), timeout=10) as client:
            if manual_code is not None:
                if not isinstance(manual_code, str) or not manual_code or len(manual_code) > 256:
                    raise ValueError('The pairing code is missing or invalid. Request a fresh code.')
                result = client.call('remoteControl/pairing/status', {'manualPairingCode': manual_code})
                return {'claimed': result.get('claimed') is True}
            result = client.call('remoteControl/pairing/start', {'manualCode': True})
            code, expiry = result.get('manualPairingCode'), result.get('expiresAt')
            if not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,128}', code) or \
                    type(expiry) is not int or expiry <= time.time():
                raise RuntimeError('Codex did not return a usable pairing code. Try again.')
            return {'manualPairingCode': code, 'expiresAt': expiry}

    def repair_stop(self, home):
        import signal
        import time
        from . import codex_remote as r
        from .codex_rpc import Client
        if not r.alive(home):
            return True
        # No TERM/KILL fallback. An unresponsive host may still be running the owner's repair.
        record = r.read_json(home / 'colony-daemon.json')
        deadline, cursor = time.monotonic() + 5, None
        with Client(r.socket_for(home), timeout=2) as client:
            while time.monotonic() < deadline:
                result = client.call('thread/loaded/list', dict(cursor=cursor, limit=100))
                for tid in result['data']:
                    if time.monotonic() >= deadline:
                        return False
                    thread = client.call('thread/read', {'threadId': tid, 'includeTurns': False})['thread']
                    if thread['status']['type'] not in ('idle', 'notLoaded'):
                        return False
                cursor = result.get('nextCursor')
                if not cursor:
                    if r.alive(home) and r.read_json(home / 'colony-daemon.json') == record:
                        os.kill(record['pid'], signal.SIGHUP)
                    return not r.alive(home)
        return False

    def stale(self, root):
        """Why a running console would start differently now beyond its command: one that fell back to local on a
        Codex colony hadn't checked, now that this Codex is checked and the project wants app access."""
        from . import board, codex_remote
        status = codex_remote.read_json(codex_remote.home_for(root) / "colony-status.json")
        if (status.get("mode") == "local" and status.get("reason", "").startswith(codex_remote.UNTESTED)
                and board.project_settings(root)[0].get("remote", False)
                and codex_remote.supported_version(self.version())):
            return "app access is available again on this Codex"
        return None

    # PROVIDER: Codex sandboxes its commands with bubblewrap on Linux. Ubuntu 24.04 and later forbid the user
    # namespaces bubblewrap needs unless an AppArmor profile allows them: without one, a Codex agent or consultant
    # can't run a command, or even read a file, in its read-only or workspace sandbox.
    APPARMOR = ("abi <abi/4.0>,\ninclude <tunables/global>\n\nprofile codex-bwrap "
                "/{usr/bin/bwrap,home/*/.codex/packages/standalone/releases/*/codex-resources/bwrap} "
                "flags=(unconfined) {\n  userns,\n\n  include if exists <local/codex-bwrap>\n}\n")

    def sandbox_problem(self, run=None):
        """Why Codex's sandbox can't start on this machine, with the fix; None when it can (or isn't Linux's)."""
        import shutil
        import subprocess
        if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
            return None
        try:
            r = (run or subprocess.run)(["bwrap", "--unshare-net", "--ro-bind", "/", "/", "true"], capture_output=True,
                                        text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode == 0:
            return None
        return ("Codex's sandbox can't start here (" + (r.stderr.strip().splitlines() or ["bwrap failed"])[-1] + "), so "
                "Codex can't run commands or read files in it. On Ubuntu, allow bubblewrap its user namespaces: "
                "printf '" + self.APPARMOR.replace("\n", "\\n") + "' | sudo tee /etc/apparmor.d/codex-bwrap && "
                "sudo apparmor_parser -r /etc/apparmor.d/codex-bwrap")

    # PROVIDER: a consult keeps the shell (in its read-only sandbox, to read the project) and loses all else it could
    # reach out through or spend on: the person's apps, plugins and hooks, image making, goals, helpers of its own
    # (colony-codex's audit, Oct 27; checked on Codex 0.165: only its own built-in tools, none of the person's servers).
    CONSULT_OFF = ("hooks", "apps", "plugins", "image_generation", "goals", "multi_agent")

    def _hand_hooks(self):
        """PROVIDER: pin only the shell check in this invocation. No global trust switch or config writes."""
        from . import board, codex_remote
        config = {"features.hooks": True, "hooks.PreToolUse": hand_hooks(self)["PreToolUse"]}
        if board.registry()["settings"].get("trust"):
            # Codex hooks/list for this exact session-flags entry. Changed commands require fresh review.
            config["hooks.state"] = {"/<session-flags>/config.toml:pre_tool_use:0:0": {
                "trusted_hash": "sha256:ad778392366aad579d450c7dbcc17ce5fb19564f1efebb45574b01da1d885e62"}}
        return codex_remote.flags(config)

    def hand_command(self, model, effort, cwd, out, permissions):
        """PROVIDER: `codex exec` at the tier's pair, in the agent's folder; exec never asks for an approval (it has no
        such option, checked on Codex 0.169). Full permissions where the project has them, else its workspace sandbox
        with colony's records writable; read-only where the project plans only. The person's own config and rules
        hold, as in their consoles."""
        from .board import home
        perms = {"all": self.permissions["all"], "plan": ["-s", "read-only"]}.get(
            permissions, ["-s", "workspace-write", "--add-dir", str(home())])
        return [self.program, "exec", "-m", model, *(["-c", f"model_reasoning_effort={effort}"] if effort else []),
                *perms, *self._hand_hooks(), "--skip-git-repo-check", "-o", str(out), "-C", str(cwd), "-"]

    def hand_resume_command(self, model, effort, cwd, out, permissions, session):
        """PROVIDER: `codex exec resume SESSION -`, as hand_command set it up (resume takes no -s, -C or --add-dir: the
        sandbox goes as config, and the folder is the run's own). Tried on Codex 0.172, Nov 24: a run stopped by
        SIGINT mid-command ("turn interrupted"), resumed this way, ran the cut-off command again and finished."""
        from .board import home
        perms = (self.permissions["all"] if permissions == "all" else
                 ["-c", 'sandbox_mode="read-only"'] if permissions == "plan" else
                 ["-c", 'sandbox_mode="workspace-write"', "-c",
                  f"sandbox_workspace_write.writable_roots={json.dumps([str(home())])}"])
        return [self.program, "exec", "resume", "-m", model,
                *(["-c", f"model_reasoning_effort={effort}"] if effort else []), *perms, *self._hand_hooks(), "--skip-git-repo-check",
                "-o", str(out), session, "-"]

    def hand_session(self, log):
        """PROVIDER: Codex prints "session id: UUID" in the header of each exec run."""
        m = re.search(r"^session id: ([0-9a-f-]{36})\s*$", log or "", re.M)
        return m.group(1) if m else None

    def hand_changed(self, said):
        """PROVIDER: exec prints "patch: completed" after each edit it makes, and each command it runs."""
        return bool(re.search(r"^patch: completed|(?:^|&&|;|\|\|)\s*git (?:-C \S+ )?commit\b", said or "", re.M))

    def consult(self, brief, model, effort, project, price=None, popen=None, *, tools=True):
        """One fresh, stateless consultation in its read-only sandbox, in an empty folder: none of the person's config
        (its MCP servers, plugins, connectors) or rules, hooks off, no web, nothing it could act through; it reads the
        project's files by path, as Claude Code's consult does. Codex reports tokens, not dollars: price (per 1M tokens
        in, out) turns its usage into what it cost."""
        import tempfile
        from . import tokens
        with tempfile.TemporaryDirectory(prefix="colony-consult-") as here:
            said = self._consult_in(here, brief, model, effort, price, popen, **({} if tools else {"tools": False}))
        tokens.note("codex", said.get("usage"), "consult")   # --ephemeral keeps no transcript for the count to read
        return said

    def _consult_in(self, here, brief, model, effort, price, popen, *, tools=True):
        import subprocess
        last = Path(here) / "answer.txt"
        cmd = [self.program, "exec", "-m", model, "-c", f"model_reasoning_effort={effort}", "-s", "read-only",
               "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
               *[a for f in self.CONSULT_OFF for a in ("--disable", f)], "-c", 'web_search="disabled"',
               "--json", "-o", str(last), "-C", here, "-"]
        if not tools:
            cmd[-1:-1] = ["--disable", "shell_tool", "--disable", "unified_exec"]
        pin, pout = price or (0, 0)
        cost = lambda u: ((u.get("input_tokens", 0) - u.get("cached_input_tokens", 0)) * pin
                          + u.get("cached_input_tokens", 0) * pin * self.cache_rates(model)[0] + u.get("output_tokens", 0) * pout) / 1e6
        usage = {}
        try:
            proc = (popen or subprocess.Popen)(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            import threading
            guard = threading.Timer(1800, proc.kill)    # a hung run never holds its caller (or a turbo slot) for good
            guard.daemon = True
            guard.start()
            proc.stdin.write(brief)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                u = e.get("usage") or (e.get("msg") or {}).get("usage")
                if isinstance(u, dict) and u:
                    usage = u
            proc.wait(timeout=60)
            guard.cancel()
        except (OSError, subprocess.TimeoutExpired) as err:
            return {"text": "", "cost": None, "error": err.__class__.__name__}
        return {"text": last.read_text() if last.exists() else "", "cost": cost(usage) if price else None,
                "usage": usage, "error": None if last.exists() else "no answer"}

    # PROVIDER: Codex can't list a process's tools, so the ones the scout doesn't need are turned off (the shell,
    # connectors, plugins, hooks, image tools, goals); what's left stays in its read-only sandbox, with none of the
    # person's config or rules (a command a rule allows runs outside the sandbox). Its search opens only what the
    # search index knows, so no address a page makes up can carry anything out. Checked on Codex 0.160.
    SCOUT_OFF = ("hooks", "shell_tool", "unified_exec", "apps", "plugins", "view_image", "image_generation", "goals")

    # PROVIDER: in the room (room.py) Codex keeps its own sandbox and is not wrapped in the room's (its own binds /,
    # and sandboxes binding / have hung here in mount locking; one inside another adds that risk). Not checked live: whether
    # its shell is truly off. Memory Research's runs found it can't be (it reads any file in read-only mode), so the
    # room logs any command it runs as a tool call outside the allowed set, and Codex stays off research by default.
    room_sandbox = False
    ROOM_TOOLS = ("web_search",)

    def room_command(self, model, effort, work, out, tools=True):
        return [self.program, "exec", *(["-m", model] if model else []),
                *(["-c", f"model_reasoning_effort={effort}"] if effort else []),
                "-s", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                *[a for f in self.SCOUT_OFF for a in ("--disable", f)],
                "-c", 'web_search="indexed"' if tools else 'web_search="disabled"',
                "-c", "project_doc_max_bytes=0", "--json", "-o", str(Path(out) / "answer.txt"), "-C", str(work), "-"]

    def room_events(self, event):
        item = event.get("item") if isinstance(event.get("item"), dict) else None
        if not item or event.get("type") not in ("item.started", "item.completed"):
            return []
        kind = item.get("type") or item.get("item_type")
        if kind in ("agent_message", "reasoning", "todo_list", None):
            return []
        if event.get("type") == "item.completed" and kind == "command_execution":
            return []                                  # its start was logged; once is enough
        return [{"tool": kind, "input": {k: v for k, v in item.items() if k not in ("id", "type", "item_type",
                                                                                     "aggregated_output")}}]

    def room_result(self, events, out):
        answer = Path(out) / "answer.txt"
        text = answer.read_text() if answer.exists() else ""
        usage = next((e.get("usage") for e in reversed(events) if e.get("type") == "turn.completed"), None)
        why = next((str((e.get("error") or {}).get("message") if isinstance(e.get("error"), dict) else e.get("message"))
                    for e in reversed(events) if e.get("type") in ("turn.failed", "error")), None)
        return {"text": text, "usage": usage, "error": None if text.strip() else (why or "no answer")[:300]}

    def discover(self, run=None):
        """The models this account can run, from Codex's own catalog of them, with each one's effort levels;
        what it keeps hidden (internal models) is left out. Nothing is called."""
        return self.catalog_snapshot()[0]

    def catalog_snapshot(self):
        """Read model rows and their actual writer version together, not the installed CLI's version."""
        from . import board
        import re
        source = self.config_home()
        paths = [source / 'models_cache.json']
        # Only hosts sharing this sign-in may supply this account's catalog. Prefer
        # the newer client, then its freshest snapshot; never union removed models.
        for host in board.codex_homes().glob('*'):
            auth = host / 'auth.json'
            if auth.is_symlink() and auth.resolve() == (source / 'auth.json').resolve():
                paths.append(host / 'models_cache.json')
        snapshots = []
        source_identity = None
        for path in paths:
            try:
                catalog = json.loads(path.read_text())
                if not isinstance(catalog.get('models'), list):
                    continue
                if path == paths[0]:
                    source_identity = catalog.get('identity')
                elif source_identity and catalog.get('identity') and catalog['identity'] != source_identity:
                    continue                   # a shared auth link can outlive an account change
                version = tuple(map(int, re.findall(r'\d+', catalog.get('client_version') or '')[:3]))
                snapshots.append((version, catalog.get('fetched_at') or '', str(path), catalog))
            except (OSError, ValueError, AttributeError, TypeError):
                continue
        if not snapshots:
            return [], {}
        _, _, path, catalog = max(snapshots, key=lambda x: x[:3])
        known = dict(self.models)
        name = lambda m: known.get(m["slug"]) or re.sub(r"-(?=[A-Za-z])", " ", m.get("display_name") or m["slug"])
        found = [(m["slug"], name(m),
                 [x["effort"] if isinstance(x, dict) else x for x in m.get("supported_reasoning_levels") or []] or list(self.efforts))
                for m in catalog.get("models", []) if m.get("visibility") == "list" and m.get("slug")]
        return found, dict(source=str(source.resolve()), path=path, identity=catalog.get('identity'), client_version=catalog.get('client_version'),
                           fetched_at=catalog.get('fetched_at'))

    # PROVIDER: left alone, Codex compacts a conversation at 90% of its model's nominal window (its catalog sets no
    # limit): leads ran to ~450k of the 475k window it reports, past colony's refresh at context.SOFT of it, because
    # colony refreshes only between turns and a Codex lead works an item through in one turn (R230: a quarter of
    # their input past 150k, Nov 15 - Dec 5). Told a limit, it compacts there, mid-turn too, and colony's hooks
    # restore what its compaction leaves out as they do at its own. A little above SOFT, so colony's refresh at a
    # pause, with its carry-over, still comes first where a turn ends in time.
    COMPACT_SHARE = 0.65

    def compact_limit(self, model):
        """The size Codex is told to compact a conversation of `model` at (model_auto_compact_token_limit):
        COMPACT_SHARE of the window it reports for the model, which context.py reads from its token counts (the
        catalog's context_window times its effective_context_window_percent). None where the catalog lacks it."""
        if not model:
            return None
        try:
            rows = json.loads(Path(self.catalog_snapshot()[1]['path']).read_text()).get('models') or []
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            return None
        for m in rows:
            if isinstance(m, dict) and m.get('slug') == model and isinstance(m.get('context_window'), int):
                window = m['context_window'] * (m.get('effective_context_window_percent') or 100) // 100
                return int(window * self.COMPACT_SHARE) or None
        return None

    # --- the probes of its facts (FACTS, R238): no account and no model, each run against a stand-in for its API
    # PROVIDER: Codex counts a hook's text at 4 bytes a token and keeps 2,500 tokens of it, its start and end, the middle
    # left out and the whole put in a file (0.174; R236: on Nov 27 it cut a 9,274-character message at 416); a hook's
    # own additionalContextLimit raises that.
    hook_shown = 10_000

    def _probe_model(self):
        """A model this account's catalog lists, with its nominal window: (slug, context_window)."""
        rows = json.loads(Path(self.catalog_snapshot()[1]["path"]).read_text()).get("models") or []
        return next((m["slug"], m["context_window"]) for m in rows
                    if m.get("visibility") == "list" and isinstance(m.get("context_window"), int))

    def _stand_in_exec(self, folder, args=(), reply=None):
        """`codex exec` against a stand-in for its API, in a home of its own holding a copy of this account's model
        catalog (its tools and windows come from there): (what it printed, the requests it made, its home)."""
        import shutil
        import subprocess
        from .codex_remote import toml
        home, work = folder / "home", folder / "work"
        home.mkdir()
        work.mkdir()
        (home / "auth.json").write_text("{}")
        shutil.copy(self.catalog_snapshot()[1]["path"], home / "models_cache.json")
        with _StandIn(reply or (lambda path, n: _responses(_said("ok")))) as stand:
            (home / "config.toml").write_text(
                'model_provider="stand-in"\n[model_providers.stand-in]\n' + "".join(
                    f"{k}={toml(v)}\n" for k, v in dict(name="stand-in", base_url=stand.url, wire_api="responses",
                                                        requires_openai_auth=False, supports_websockets=False).items()))
            env = _probe_env(folder, ("OPENAI_", "CODEX_", "COLONY_"), CODEX_HOME=str(home))
            done = subprocess.run([self.program, "exec", "--skip-git-repo-check", "-c", "check_for_update_on_startup=false",
                                   "-c", "analytics.enabled=false", "--disable", "apps", "-s", "read-only",
                                   "-m", self._probe_model()[0], *args, "hi"], cwd=work, env=env, capture_output=True,
                                  text=True, timeout=PROBE_WAIT, stdin=subprocess.DEVNULL)
        # stdin closed: with one left open `codex exec` waits on it until the timeout; `--disable apps` keeps it off
        # the network (its apps connector); its hook spill goes under TMPDIR, the probe's own folder (_probe_env)
        return done.stdout + done.stderr, list(stand.requests), home

    def probe_hook_shown(self):
        """R238: two SessionStart hooks printing hook_shown bytes and one more: how much of each reached the request."""
        import tempfile
        from .codex_remote import toml
        with tempfile.TemporaryDirectory(prefix="colony-fact-") as folder:
            texts, hooks = _hook_texts(Path(folder), (self.hook_shown, self.hook_shown + 1))
            _, requests, _ = self._stand_in_exec(Path(folder), ["-c", f"hooks.SessionStart={toml(hooks)}",
                                                                "--dangerously-bypass-hook-trust"])
        return _hook_reading(requests, texts)

    def probe_compaction(self):
        """R238, as R230's native test: a turn whose first step reports its conversation's size, then calls a tool; whether
        Codex compacts before its next step. Told a limit of 1,000 at 5,000; left alone at 88% and 92% of the window."""
        import tempfile
        model, window = self._probe_model()
        step = dict(type="custom_tool_call", name="exec", call_id="probe", id="probe-call", input='text("probe")')
        found = {}
        for name, tokens, args in (("told", 5_000, ["-c", "model_auto_compact_token_limit=1000"]),
                                   ("at_88", int(window * .88), []), ("at_92", int(window * .92), [])):
            with tempfile.TemporaryDirectory(prefix="colony-fact-") as folder:
                said, requests, home = self._stand_in_exec(Path(folder), args, lambda path, n, tokens=tokens: _responses(
                    step if n == 1 else _said("ok"), tokens if n == 1 else 10))
                if len(requests) < 2:
                    raise RuntimeError(f"the turn ended after {len(requests)} step(s): {said[-300:]}")
                found[name] = any(b'"type":"compacted"' in f.read_bytes() for f in (home / "sessions").rglob("*.jsonl"))
        return found, (f"{model} ({window:,} window): told 1,000, compacted at 5,000: {found['told']}; left alone, at 88%: "
                       f"{found['at_88']}, at 92%: {found['at_92']}")

    def _app_schema(self):
        """The app-server's own JSON schema, as the installed Codex generates it: its definitions."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory(prefix="colony-fact-") as folder:
            env = _probe_env(Path(folder), ("OPENAI_", "CODEX_", "COLONY_"), CODEX_HOME=folder)
            subprocess.run([self.program, "app-server", "generate-json-schema", "--out", folder], env=env,
                           capture_output=True, timeout=PROBE_WAIT, stdin=subprocess.DEVNULL, check=True)
            return json.loads((Path(folder) / "codex_app_server_protocol.v2.schemas.json").read_text())["definitions"]

    def probe_credit_report(self):
        """R238: whether its rate-limit report still carries credits.hasCredits, which colony's credit stop reads."""
        defs = self._app_schema()
        fields = lambda name: set((defs.get(name) or {}).get("properties") or ())
        got = {"credits": "credits" in fields("RateLimitSnapshot"), "hasCredits": "hasCredits" in fields("CreditsSnapshot")}
        return got, (f"RateLimitSnapshot.credits: {got['credits']}; CreditsSnapshot: "
                     f"{', '.join(sorted(fields('CreditsSnapshot'))) or 'none'}")

    def probe_start_controls(self):
        """R238: any field on thread/start or turn/start about credits, spending, billing or the subscription."""
        defs = self._app_schema()
        if "TurnStartParams" not in defs:
            raise LookupError("no TurnStartParams in its schema")
        got = sorted(f"{name}.{field}" for name in ("ThreadStartParams", "TurnStartParams")
                     for field in (defs.get(name) or {}).get("properties") or ()
                     if re.search(r"credit|spend|billing|subscription|overage|allowance|budget", field, re.I))
        return got, ", ".join(got) or "none on thread/start or turn/start"

    def probe_repeated_count(self):
        """R238: in Codex's newest own transcripts by the installed version (its home's and colony's hosts'), each token
        count repeating the one before it (the same last_token_usage), and whether its running total repeats too. Real
        transcripts, not a stand-in run: the repeats came with rate-limit readings, which a stand-in sends none of."""
        version = re.search(r"\d+\.\d+\.\d+", self.version() or "")
        if not version:
            raise LookupError("no installed version")
        from . import board
        files = [*self.config_home().glob("sessions/*/*/*/rollout-*.jsonl"),
                 *board.codex_homes().glob("*/sessions/*/*/*/rollout-*.jsonl")]
        read = counts = repeats = missed = 0
        for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:300]:
            try:
                with open(f, "rb") as fh:
                    if ((json.loads(fh.readline()).get("payload") or {}).get("cli_version")) != version[0]:
                        continue
                    read, last = read + 1, None
                    for raw in fh:
                        if b'"token_count"' not in raw:
                            continue
                        info = (json.loads(raw).get("payload") or {}).get("info") or {}
                        usage, total = info.get("last_token_usage"), (info.get("total_token_usage") or {}).get("total_tokens")
                        if not usage:
                            continue
                        counts += 1
                        if last and usage == last[0]:
                            repeats, missed = repeats + 1, missed + (total != last[1])
                        last = (usage, total)
            except (OSError, ValueError):
                continue
            if read >= 40:
                break
        if counts < 20:
            raise LookupError(f"only {counts} token counts from Codex {version[0]} to read")
        return {"same_total": not missed}, (f"{repeats} repeated count(s) in {counts:,} across {read} transcripts of "
                                            f"Codex {version[0]}; {missed} with another running total")

    @property
    def models(self):
        """Stable suggestions plus the new generation only once this installation advertises it."""
        models = [("gpt-6-astra", "GPT-6 Astra"), ("gpt-5.6-sol", "GPT-5.6 Sol"),
                  ("gpt-5.6-terra", "GPT-5.6 Terra"), ("gpt-5.6-luna", "GPT-5.6 Luna")]
        try:
            catalog = json.loads((self.config_home() / "models_cache.json").read_text())
            visible = {m.get("slug") for m in catalog.get("models", []) if m.get("visibility") == "list"}
        except (OSError, ValueError, AttributeError, TypeError):
            visible = set()
        return models + [(slug, label) for slug, label in (("gpt-6-sol", "GPT-6 Sol"), ("gpt-6-luna", "GPT-6 Luna"))
                         if slug in visible]
    mark = "›"
    screen_reports_background = False
    instructions = "AGENTS.md"
    enter_after = 0.6       # typed text arriving at once reads to it as a paste, which swallows an Enter right after
    scrolled_marker = ""
    scrolls_in_tmux = True  # inline (--no-alt-screen), no mouse of its own: its scrollback is tmux's
    app, reach = "ChatGPT", "Reach it from ChatGPT"
    legacy_hooks = {"SessionStart": "colony notes --deliver --session", "UserPromptSubmit": "colony notes --deliver",
                    "Stop": "colony turn && printf '{}\\n'"}
    hooks = {"SessionStart": "colony notes --deliver --session --console codex",
             "UserPromptSubmit": "colony notes --deliver --console codex",
             "Stop": "colony turn --console codex && printf '{}\\n'",
             "PreCompact": "colony context --hook before --console codex"}  # Stop requires JSON output
    # PROVIDER: Codex matches its shell and unified exec (exec_command) as Bash, the command at tool_input.command
    # (learn.chatgpt.com/docs/hooks), nested calls from code mode too. Its sleep tool is left alone: it ends when news
    # arrives (waits_for_news: the watcher types Colony's in), so a long one is a free wait; the guidance asks for one long sleep rather than short ones.
    # PROVIDER: its helpers start through its spawn tool, whose full name carries a prefix (collaborationspawn_agent on
    # Codex 0.172, Nov 27: a matcher of the short name alone, or its alias Agent, never fired; matchers are regexes):
    # a colony tier going to another program this time is caught there (hand.py).
    tool_hooks = {"PreToolUse": [("Bash", "colony context --hook wait --console codex"),
                                 (".*spawn_agent", "colony hand --hook --console codex")]}
    SHELL_TOOLS, HOOK_NEEDS_JSON = ("Bash", "exec_command", "shell", "shell_command", "local_shell"), True
    # PROVIDER: of 126 `[colony]` lines typed into a Codex console mid-turn (Nov 22 - Dec 5), 124 were followed at once
    # by its prompt hook's text (.board/kept/production/mail-rereads.md). Not yet checked on Claude Code, which
    # rarely checks its mail mid-turn.
    MAIL_MIDTURN = True
    WAIT_FREE = ("Waiting on a clock means coming back to check. Start the command and wait on its running cell, or "
                 "use one long sleep by your sleep tool or wait_agent with a long timeout: both end when news arrives. "
                 "Or wait inside one command until it's true: `until <check>; do sleep 2; done`.")
    # colony's permission choices, in Codex's terms
    # PROVIDER: "auto" is Codex's automatic review of its approval requests, in its workspace-write sandbox (0.166)
    permissions = {"ask": ["-a", "on-request", "-s", "workspace-write"], "edits": ["-a", "never", "-s", "workspace-write"],
                   "auto": ["--approve-for-me"],
                   "all": ["--dangerously-bypass-approvals-and-sandbox"], "plan": ["-a", "on-request", "-s", "read-only"]}
    DELIVERY = ("\n- Colony's Codex hooks deliver notes and mail at session start and before each prompt, and record "
                "questions when a turn ends. The board's launch command supplies them; review them in `/hooks`. If hooks have not "
                "delivered notes at session start or when a `[colony]` line arrives, run "
                "`colony notes --deliver --console codex` and act on what it prints. Outside the matching board "
                "console, explicitly choose the intended project before manual delivery; do not infer it from a shared folder.\n")
    # PROVIDER: only Codex has a native goal; colony progress sets and refreshes it (continuation.py).
    # Nov 26, a project's report: a lead told to set its goal set it in its own words, which read as the person's, so
    # the next version's goal could not replace it; colony sets each version's goal at the lead's first idle.
    GOAL = ("- As lead, leave the native goal (/goal) to colony: it sets each version's goal when the version starts "
            "and the next one's after it; one you set yourself reads as the person's.\n")

    def answers(self, run=None, timeout=PROBE_WAIT):
        from . import bench
        cheap = (bench.tiers_for("codex").get("rote") or {}).get("model")

        def read(r, here):
            last = Path(here) / "answer.txt"
            said = last.read_text().strip() if last.exists() else ""
            return bool(said), ""
        return self._probe(lambda here: [self.program, "exec", *(["-m", cheap] if cheap else []),
                                         "-c", "model_reasoning_effort=low", "-s", "read-only", "--skip-git-repo-check",
                                         "--ephemeral", "--ignore-user-config", "-o", str(Path(here) / "answer.txt"),
                                         "-C", here, "-"], run, timeout, dict(os.environ, CODEX_HOME=str(self.config_home())), read)

    def signed_in(self, run=None):
        """Whether Codex is signed in here, by its own status (no tokens spent)."""
        import subprocess
        try:
            env = dict(os.environ, CODEX_HOME=str(self.config_home()))
            r = (run or subprocess.run)([self.program, "login", "status"], capture_output=True, text=True,
                                       timeout=15, env=env)
        except (OSError, subprocess.TimeoutExpired):
            return None
        out = (r.stdout + r.stderr).strip().lower()       # it reports on stderr
        if out.startswith("logged in"):
            return True
        return False if out.startswith("not logged in") else None

    # PROVIDER: Codex's device-code login avoids a localhost callback on the person's phone.
    def signin_command(self):
        return [self.program, "login", "--device-auth"]

    def signin_environment(self):
        return dict(_signin_environment(), CODEX_HOME=str(self.config_home()), BROWSER="true")

    signin_help = ("Open the OpenAI sign-in link and enter the device code shown here. Then return here; "
                   "the board confirms it automatically. Device-code login must be enabled in your ChatGPT security settings.")

    def signin_prompt(self, text):
        url = _signin_url(text, {("auth.openai.com", "/codex/device")})
        # Native Codex presents the device code on its own line, including when ANSI colour surrounds it.
        plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        code = re.search(r"(?m)^\s*([A-Z0-9]{4}-[A-Z0-9]{4,5})\s*$", plain)
        return {"url": url, "code": code[1], "accept_code": False} if url and code else {}

    def signin_refresh(self, root):
        # PROVIDER: a remote app host outlives its console and caches authentication. Drain only while idle.
        from . import codex_remote
        return codex_remote.drain(codex_remote.home_for(root))

    def update(self):
        """Install the newest Codex beside the running one (its own updater)."""
        return _run([self.program, "update"], timeout=600)

    def startup_files(self, root):
        """What Codex reads only when it starts, among what colony writes: the tier overlays."""
        return [root / ".codex" / "agents" / f"{self.helper_name(t)}.toml" for t in self.HELPER_BRIEF]

    def helper_start(self, payload):
        """PROVIDER: its spawn tool's input (Codex 0.172, Nov 27): agent_type where the tiers are registered, as in
        colony's consoles, fork_turns, task_name, and the brief as message, encrypted: it can't be read. The tier is
        its agent_type, else a task name that begins with the tier (colony_routine_..., routine_...). The payload's own
        agent_type, beside tool_input, is the agent making the call, not the one it starts."""
        if not str(payload.get("tool_name") or "").endswith("spawn_agent"):
            return None
        given = payload.get("tool_input") or {}
        task = str(given.get("task_name") or "")
        name = given.get("agent_type")
        if not name:
            low = task.lower().replace("-", "_")
            name = next((self.helper_name(t) for t in self.HELPER_BRIEF
                         for w in (self.helper_name(t).replace("-", "_"), t.replace("-", "_"), t.replace("-", ""))
                         if low == w or low.startswith(w + "_")), None)
        return {"name": name, "prompt": None, "isolation": None, "description": task}

    def hands_out(self, permissions):
        """PROVIDER: its hook can't read the brief, so its agent starts the run itself (colony hand --start), from its
        own shell: only one outside its sandbox can, which is the project's "all" (checked on Codex 0.172, Nov 27: in
        its workspace sandbox the network and the other program's own folder are closed to a command)."""
        return permissions == "all"

    HELPER_CALL = ("spawn one with agent_type set to its name, fork_turns \"none\", and a task_name that begins with "
                   "the item it serves (r109_pages); its model and effort come from it, and its task name is its id "
                   "for colony job")
    HELPER_BRIEF = {"routine": "Colony's routine tier: ordinary work, building, editing, looking things up across files",
                    "step-up": "Colony's step-up tier: one turn of diagnosis where work has stalled, been retried or redone, or needs the strongest reasoning here: names the next step, builds nothing",
                    "chores": "Colony's chores tier: simple work that takes minor discernment, small edits, short clear instructions, light checks",
                    "rote": "Colony's rote tier: clear, mechanical tasks, copying, renaming, running a named command or test, simple lookups"}

    @staticmethod
    def helper_name(tier):
        return "colony-" + tier.replace("-", "")

    def write_helpers(self, root, tiers, project=None):
        """A config overlay per tier in .codex/agents (model and reasoning effort), which the console command
        registers as a named agent; the agent spawns it by agent_type. Verified on Codex 0.154 by colony-codex
        (docs/codex-helper-tiers.md there). A new or changed tier takes hold when the console next starts.
        project: where the overlays name the running notes, when root is only where they are kept (the app host's
        helper generations): until Dec 13 its helpers were sent to notes under that folder, which no lead reads."""
        changed = []
        for tier in self.HELPER_BRIEF:
            t = tiers.get(tier)
            changed += _keep(root / ".codex" / "agents" / f"{self.helper_name(tier)}.toml", t and (
                "# written by colony from this project's tiers (colony models); edits here are replaced\n"
                # Codex 0.159 also finds these by itself in .codex/agents, as roles that must carry a name
                f"name = {json.dumps(self.helper_name(tier))}\n"
                f"description = {json.dumps(self.HELPER_BRIEF[tier])}\n"
                f"model = {json.dumps(t['model'])}\n" + (f"model_reasoning_effort = {json.dumps(t['effort'])}\n" if t.get("effort") else "")
                + f"developer_instructions = {json.dumps(helper_body(project or root, tier))}\n"))
        return changed


    def stop_console_host(self, root):
        from . import codex_remote
        return codex_remote.stop_host(root)

    def hibernate(self, root):
        """Its app host sleeps with its console: it holds the conversation in memory, and the ChatGPT app reaches the
        project through it, which a sleeping project can't be reached by anyway. Drained only gracefully, while every
        thread it has is at rest; one that won't drain keeps the console awake. Waking, launch() starts a fresh host and
        attaches it to the same thread (codex_remote.attach, thread/resume). The installation's repair host
        (colony/repair.py) has its own home and is never touched here."""
        from . import codex_remote
        from .codex_rpc import RPCError
        home = codex_remote.home_for(root)
        if not codex_remote.alive(home):
            return True
        try:
            return codex_remote.drain(home)
        except (OSError, RPCError, ValueError):
            return False

    def command(self, label, s, resume=None, root=None):
        if root:
            parts = own_module('colony.codex_remote') + ['launch', '--project', str(root),
                     '--settings', json.dumps(s, sort_keys=True)]
            if resume:
                parts += ['--resume', resume]
            return shlex.join(parts)
        return self.local_command(label, s, resume, root)

    def local_command(self, label, s, resume=None, root=None, *, register_helpers=True):
        """The person's own `codex`: inline, so its console keeps scrollback, without the update question at
        start; the project's permissions, model and effort. Remote lifecycle lives in codex_remote."""
        from .board import home
        parts = ["codex", "--no-alt-screen", "-c", "check_for_update_on_startup=false"]
        perms = self.permissions.get(s.get("permissions") or "ask", [])
        parts += perms
        if "workspace-write" in perms:
            parts += ["--add-dir", shlex.quote(str(home()))]    # colony keeps its records there: its commands must write
        if s.get("model"):
            parts += ["-m", shlex.quote(s["model"])]
        if s.get("effort"):
            parts += ["-c", shlex.quote(f"model_reasoning_effort={s['effort']}")]
        limit = self.compact_limit(s.get("model"))     # PROVIDER: where it compacts by itself (COMPACT_SHARE)
        if limit:
            parts += ["-c", f"model_auto_compact_token_limit={limit}"]
        # Codex 0.154 discovers project hook files in the main checkout even when cwd is a linked worktree.
        # Session flags work for both fresh and resumed consoles, without editing another checkout or user config.
        for event, entries in hook_entries(self).items():
            from .codex_remote import toml
            value = f'hooks.{event}={toml(entries)}'
            parts += ["-c", shlex.quote(value)]
        from . import connections                       # the outside services granted it
        parts += [shlex.quote(x) for x in connections.codex_args(root)]
        # Codex runs a hook only once it is trusted: these are colony's own, given in this very command, so with the
        # person's trust setting on (as the app path's trust_hooks requires) they run without a stored trust.
        from .board import registry
        if registry()["settings"].get("trust"):
            parts += ["--dangerously-bypass-hook-trust"]
        # the helper tiers, registered for this session (a project file would need the project trusted first);
        # each overlay holds its tier's model and effort (write_helpers)
        from .board import workdir
        for tier in (self.HELPER_BRIEF if root and register_helpers else ()):
            overlay = workdir(root) / ".codex" / "agents" / f"{self.helper_name(tier)}.toml"
            if overlay.exists():
                name = self.helper_name(tier)
                parts += ["-c", shlex.quote(f"agents.{name}.description={json.dumps(self.HELPER_BRIEF[tier])}"),
                          "-c", shlex.quote(f"agents.{name}.config_file={json.dumps(str(overlay))}")]
        if resume:
            parts += ["resume", shlex.quote(resume)]
        return " ".join(parts)

    # PROVIDER: Codex reads AGENTS.override.md in a folder instead of its AGENTS.md (at most one file per folder:
    # learn.chatgpt.com/docs/agent-configuration/agents-md). A private project's instructions are that file: the
    # project's own AGENTS.md, then colony's section, refreshed at each wiring, so an edit to AGENTS.md reaches its
    # agent from the next one (board start, daily, colony track). The first line marks it as colony's.
    OVERRIDE_MARK = ("<!-- written by colony for a private project: this folder's AGENTS.md, then colony's section; "
                     "edit AGENTS.md, as this file is replaced -->\n")
    private_files = ("AGENTS.override.md", ".codex/agents/colony-*.toml")
    other_instruction_paths = ("AGENTS.override.md",)

    def wire(self, root, protocol, private=False):
        """Install instructions and retire our old file hooks; launch flags now supply them in every checkout.
        Private, the instructions go in AGENTS.override.md, and colony's section comes out of AGENTS.md."""
        if private:
            return self._wire_private(root, protocol)
        path = root / "AGENTS.md"
        have = path.read_text() if path.exists() else ""
        block = self._block(root, protocol)
        marker = "## This project is part of a colony"
        if marker in have:
            start = have.index(marker)
            end = have.find("\n## ", start + 5)
            _keep(path, have[:start] + block + (have[end + 1:] if end != -1 else ""))
        else:
            _keep(path, have + ("\n" if have and not have.endswith("\n") else "") + block)
        self._retire_hooks(root)

    def _wire_private(self, root, protocol):
        override = root / "AGENTS.override.md"
        if override.exists() and not override.read_text().startswith(self.OVERRIDE_MARK):
            raise ValueError(f"{override} is the project's own, and Codex reads only one instructions file per folder: "
                             "colony can't add its section privately here")
        _cut(root / "AGENTS.md", ("## This project is part of a colony",))
        own = (root / "AGENTS.md").read_text() if (root / "AGENTS.md").exists() else ""
        _keep(override, self.OVERRIDE_MARK + own + ("\n" if own and not own.endswith("\n") else "")
              + self._block(root, protocol))
        self._retire_hooks(root)

    def strip_instructions(self, root):
        headings = ("## This project is part of a colony",)
        path = root / self.instructions
        _cut(path, headings)
        # PROVIDER: Codex reads the override in place of the shared file. Drop colony's generated copy if its
        # remaining instructions are already in the shared file, so Codex picks up future edits there directly.
        override = root / "AGENTS.override.md"
        if _cut(override, headings) and override.exists():
            own = path.read_text() if path.exists() else ""
            mirror = own + ("\n" if own and not own.endswith("\n") else "")
            if override.read_text() in (self.OVERRIDE_MARK, self.OVERRIDE_MARK + mirror):
                override.unlink()

    def _block(self, root, protocol):
        block = protocol.lstrip("\n").rstrip("\n") + self.DELIVERY + self.GOAL
        memory = claude_memory(root)
        if memory:                                  # what its Claude Code agent learned stays with the project
            block += (f"- What this project's Claude Code agent learned working here is in `{memory}` and the files it "
                      "links: read it as background at the start of a session. The person's standing rules are not kept "
                      "there but by colony, which hands them to you as each session starts; record a new one with "
                      "`colony rule`.\n")
        return block

    def _retire_hooks(self, root):
        settings = root / ".codex" / "hooks.json"
        if settings.exists():
            cfg = json.loads(settings.read_text())
            for event, entries in cfg.get("hooks", {}).items():
                if event not in self.hooks:
                    continue
                for entry in entries:
                    entry["hooks"] = [h for h in entry.get("hooks", []) if not self._owned_hook(event, h)]
                cfg["hooks"][event] = [entry for entry in entries if entry.get("hooks")]
            _keep(settings, json.dumps(cfg, indent=2) + "\n")

    def _owned_hook(self, event, hook):
        return (hook.get("type") == "command"
                and hook.get("command") in (self.hooks.get(event), self.legacy_hooks.get(event)))

    def wired(self, root, private=False):
        path = root / ("AGENTS.override.md" if private else "AGENTS.md")
        settings = root / ".codex" / "hooks.json"
        try:
            hooks = json.loads(settings.read_text()).get("hooks", {}) if settings.exists() else {}
        except (OSError, ValueError):
            return False
        return ("## This project is part of a colony" in (path.read_text() if path.exists() else "")
                and not any(self._owned_hook(event, h) for event in self.hooks
                            for entry in hooks.get(event, []) for h in entry.get("hooks", [])))

    def model_name(self, value):
        return dict(self.models).get(value, value)

    def own_defaults(self):
        """The model and effort in the person's ~/.codex/config.toml, if it names them."""
        try:
            import tomllib
            cfg = tomllib.loads((self.config_home() / "config.toml").read_text())
        except (ImportError, OSError, ValueError):
            cfg = {}
        return {"model": cfg.get("model") or None, "effort": cfg.get("model_reasoning_effort") or None}

    def turn_text(self, payload, wait=None):
        """The Stop hook supplies the final reply directly, including on sessions with no transcript. PROVIDER: where
        it hands over none, the turn's prose is read from its rollout, again for a moment while Codex may still be
        writing it (turn_prose)."""
        last = (payload.get("last_assistant_message") or "").strip()
        if last:
            return payload.get("turn_id"), last
        return payload.get("turn_id"), turn_prose(self, payload.get("transcript_path"), TURN_WAIT if wait is None else wait)

    def conversation(self, payload):
        return payload.get("session_id"), payload.get("transcript_path")

    goal_limit = 4000     # PROVIDER: thread/goal/set rejects longer objectives before changing the goal.

    @staticmethod
    def goal_client(root, timeout=15):
        """Codex keeps one native goal per thread, read and set over its app-server control socket."""
        from . import codex_remote
        from .codex_rpc import Client
        socket = codex_remote.socket_for(codex_remote.home_for(root))
        if not socket.exists():
            # Dec 12, a project's report: the bare message left its agent guessing; it now says what keeps it local
            from . import board
            why = codex_remote.remote_problem(root, board.project_settings(root)[0])
            raise FileNotFoundError("Native goal control is unavailable; bounded continuation is not active"
                                    + (f": {why}" if why else " (its console has no local goal connection)")
                                    + ". The hold shown is still what holds the project.")
        return Client(socket, timeout=timeout)

    def history_text(self, root, limit=200_000):
        return None

    # What Codex says when the network ended a turn or a helper after its own retries (a reply cut short for another
    # reason, "Incomplete response returned", is not one), and the kinds it gives a turn's error.
    NETWORK = re.compile(r"stream disconnected before completion(?!: Incomplete response)|error sending request|"
                         r"Connection failed|connection (?:reset|refused|closed)|Reconnecting|timed out|dns error|"
                         r"failed to lookup address|network (?:error|is unreachable)|broken pipe", re.I)
    NETWORK_KINDS = ("http_connection_failed", "response_stream_connection_failed", "response_stream_disconnected")
    api_host = "chatgpt.com"

    def network_stop(self, path):
        """As Claude Code's, from a Codex rollout: a turn that failed ends in a task_complete carrying its `error`
        (message and codex_error_info), and a helper's failure shows in the CollabAgentToolCall that saw it, as
        agents_states {thread: {"errored": message}}. PROVIDER: reads Codex's own rollout file."""
        def network(error):
            kind = error.get("codex_error_info")
            kind = next(iter(kind), None) if isinstance(kind, dict) else kind
            return kind in self.NETWORK_KINDS or (kind in (None, "other") and bool(self.NETWORK.search(error.get("message") or "")))
        stop, helpers = None, []
        for line in _newest_first(path):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            kind = p.get("type")
            if e.get("type") == "response_item" and (kind in ("reasoning", "function_call", "custom_tool_call")
                                                     or (kind == "message" and p.get("role") == "assistant")):
                return dict(stop, helpers=helpers[::-1], ok_at=_stamp(e)) if stop else None       # it replied since
            if e.get("type") != "event_msg":
                continue
            if kind == "task_complete":
                failed = network(p["error"]) if p.get("error") else False
                if stop is None:
                    if not failed:
                        return None                # its last turn ended well, or on something else
                    stop = {"key": p.get("turn_id") or e.get("timestamp"), "at": _stamp(e),
                            "error": p["error"].get("message") or ""}
                elif not failed:
                    return dict(stop, helpers=helpers[::-1], ok_at=_stamp(e))          # the turn before the drop
            elif kind in ("task_started", "turn_aborted") and stop is None:
                return None                        # a turn under way, or one the person stopped
            elif kind == "item_completed" and stop and (p.get("item") or {}).get("type") == "CollabAgentToolCall":
                item = p["item"]
                names = {a.get("thread_id"): a.get("agent_nickname") or a.get("agent_role")
                         for a in item.get("receiver_agents") or []}
                for tid, state in (item.get("agents_states") or {}).items():
                    error = state.get("errored") if isinstance(state, dict) else None
                    if error and self.NETWORK.search(error) and all(h["id"] != tid for h in helpers):
                        helpers.append({"key": f"{tid}@{e.get('timestamp')}", "id": tid, "name": names.get(tid) or tid,
                                        "at": _stamp(e), "error": error})
        return dict(stop, helpers=helpers[::-1], ok_at=0.0) if stop else None

    def mail_problem(self, text, *, stopped=False):
        # PROVIDER: Codex draws request failures with ■; a dead console may instead leave its CLI's Error line.
        marker = r"\s*■\s*"
        if stopped:
            marker = r"(?:\s*■\s*)?"
        diagnostic = _mail_diagnostic(text, r"^\s*›(?!\s*\d+\.)",
                                      marker + r"(?P<error>.+)", r"^\s*•\s", stopped)
        return _mail_reason(self, diagnostic)

    def classify(self, screen):
        """Codex shows "• Working (3s • esc to interrupt)" while it works, and a numbered choice marked `›`
        (a trust question, an approval) when it needs the person; otherwise it waits at its `›` prompt.
        PROVIDER: its live status line starts at the left edge; the same words indented are a command's output or a
        reply quoting it (Dec 3: a lead that read another console's screen kept its last output on screen, and was
        taken as working for 13 hours after its turn ended)."""
        if re.search(r"^\s*› \d+\. ", self._menu_text(screen), re.M) and not self.viewing(screen):
            return "needs you"                     # the working timer can remain on screen above the modal
        if self._working_line(screen) or re.search(r"^(?:[•◦] .*esc to interrupt|• Working \()", screen, re.M | re.I):
            return "working"
        return "idle"

    def _mine(self):
        """The folders of the projects that run on it."""
        from . import board
        return {str(Path(p).resolve()) for p in board.projects() if of(p) is self}

    def let_go(self):
        """Its app hosts outlive their consoles by design (a restart reconnects to the turn), so one whose project no
        longer runs on Codex, or left the board, is let go here."""
        from . import codex_remote
        return codex_remote.let_go(self._mine())

    def keeps(self):
        """Its app hosts, for projects that still run on it: each lives on in the scope of the console that started it."""
        from . import codex_remote
        return codex_remote.hosts(self._mine())

    def unfreeze(self, root):
        """Its app host runs the turn in a session of its own, which a console restart leaves running and reconnects
        to. A host that still answers is running the turn, however quiet: it is kept, and only the console is
        restarted onto it (False). One that doesn't is stopped, so the restart starts a fresh one (True)."""
        from . import codex_remote
        if codex_remote.responsive(root):
            return False
        codex_remote.stop_host(root)
        return True

    def busy(self, root, name):
        """Its turn runs in its app host, whatever its console shows: busy until that host is at rest."""
        return None if self.at_rest(root) else "its app host is still running a turn"

    def at_rest(self, root):
        """Its app host runs turns, and carries on an active goal, whatever its console shows (one that has ended
        leaves them running): at rest only when no host is running, or every thread it has loaded is idle with no
        active goal. Anything it can't answer counts as not at rest."""
        from . import codex_remote
        from .codex_rpc import Client
        home = codex_remote.home_for(root)
        if not codex_remote.alive(home):
            return True
        try:
            with Client(codex_remote.socket_for(home)) as client:
                return self.idle_for_goal(client, None)
        except Exception:
            return False

    def idle_for_goal(self, client, thread):
        """Only the idle wake may ignore its own loaded thread's goal. Restarts still require full rest."""
        from . import codex_remote
        if not codex_remote.idle(client):
            return False
        found = thread is None
        cursor = None
        while True:
            result = client.call('thread/loaded/list', dict(cursor=cursor, limit=100))
            for tid in result['data']:
                if tid == thread:
                    found = True
                    continue
                goal = client.call('thread/goal/get', {'threadId': tid}).get('goal')
                if goal and goal.get('status') == 'active':
                    return False
            cursor = result.get('nextCursor')
            if not cursor:
                return found

    def _working_line(self, screen):
        """PROVIDER: Codex draws a timed activity above the composer and clips the interrupt hint on narrow panes."""
        lines = screen.splitlines()
        prompt = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith("› ")), 0)
        for line in reversed(lines[:prompt]):
            if not line.strip().strip("─") or line.lstrip().startswith(("└ ", "│ ")):
                continue
            m = re.match(r"^[•◦] (?P<activity>.+? \((?P<time>(?:\d+h )?(?:\d+m )?\d+s) • "
                         r"(?:esc to interrupt\)|(?P<hint>[a-z ]*)…))", line)
            if m and "esc to interrupt".startswith(m["hint"] or ""):
                return m
            break
        return None

    def elapsed(self, screen):
        m = self._working_line(screen)
        return m["time"] if m else None

    def activity(self, screen):
        import re
        live = self._working_line(screen)
        if live:
            return {"line": live["activity"], "agents": []}
        m = None
        for m in re.finditer(r"^\s*• (Working \([^)]*\))", screen, re.M):
            pass
        return {"line": m.group(1) if m else None, "agents": []}

    def draft(self, screen):
        """What is typed at its prompt (the last `›` line that isn't an option) and not sent; its greyed hint in
        an empty prompt is dim, so it isn't a draft. None with no prompt on screen."""
        import re
        plain = lambda l: re.sub(r"\x1b\[[0-9;]*m", "", l)
        lines = screen.splitlines()
        at = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"^\s*›(?!\s*\d+\.)", plain(lines[i]))), None)
        if at is None:
            return None
        return plain(re.sub(r"\x1b\[2m.*?(\x1b\[(0|22)?m|$)", "", lines[at])).strip().lstrip("›").strip()

    _helping = {}

    def commands(self, pane):
        from . import lingering
        return lingering.codex_commands(pane)

    def background(self, path):
        from . import chat
        return chat.codex_background(path)

    def catalog_freshness(self, now):
        from . import catalog_freshness
        return catalog_freshness.codex(self, now)

    def events(self, path):
        from . import chat
        return chat.codex_events(path)

    def contexts(self, path):
        from . import chat
        return chat.codex_contexts(path)

    def helpers(self, root, now=None):
        """Its helpers at work: Codex lists none under its box (its picker keeps finished ones too), so they come from
        its thread store, each spawned with its parent's id, and are at work while their own rollout's last turn has
        started and not ended. A helper's own helpers count too, though the one between has finished: the family is
        followed down from the session. [{name, what, stats, transcript}], kept ten seconds.
        PROVIDER: Codex's state_5.sqlite threads (source subagent.thread_spawn) and rollouts."""
        import sqlite3
        import time
        from . import context
        now = time.time() if now is None else now
        kept = self._helping.get(str(root))
        if kept and now - kept[0] < 10:
            return kept[1]
        out = []
        try:
            s = context.session(root)
            path = Path(s["path"]) if s and s.get("provider") == "codex" and s.get("path") else None
            home = next((d.parent for d in (path.parents if path else []) if d.name == "sessions"), None)
            if home and (home / "state_5.sqlite").exists():
                db = sqlite3.connect(f"file:{home / 'state_5.sqlite'}?mode=ro", uri=True, timeout=1)
                try:
                    rows = db.execute("SELECT id, source, updated_at, agent_nickname, agent_role, agent_path, rollout_path "
                                      "FROM threads WHERE source LIKE '%\"thread_spawn\"%'").fetchall()
                finally:
                    db.close()
                children = {}
                for row in rows:
                    try:
                        parent = json.loads(row[1])["subagent"]["thread_spawn"]["parent_thread_id"]
                    except (ValueError, KeyError, TypeError):
                        continue
                    children.setdefault(parent, []).append(row)
                family, at = [], [s["id"]]
                while at:
                    kin = [r for a in at for r in children.get(a, []) if r not in family]
                    family, at = family + kin, [r[0] for r in kin]
                for _, _, updated, nick, role, agent, rollout in family:
                    started = (updated or 0) > now - 2 * 86400 and self.turn_started(rollout)
                    if started:
                        mins = int(max(0, now - started) // 60)
                        out.append({"name": nick or role or "helper", "what": (agent or "").rsplit("/", 1)[-1].replace("_", " "),
                                    "stats": f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m", "transcript": rollout})
        except (OSError, sqlite3.Error, KeyError, TypeError):
            out = []
        self._helping[str(root)] = (now, out)
        return out

    def active_seconds(self, root):
        """Time at work in this folder, all told, as Claude Code's: each turn's own length as Codex closes it (task_complete
        or turn_aborted, duration_ms), and a turn not closed by the time between its own lines, leaving out any gap over
        IDLE_GAP. Its conversations here, not its helpers' (theirs run inside its turns), from each thread store's
        record of where each ran; each turn counted once by its own id, and each conversation's open turn once, since
        a conversation moved to colony's own host keeps a copy of its history in both (colony-codex's review). Rollouts
        only grow, so each is read on from where the last look stopped.
        PROVIDER: Codex's state_5.sqlite threads (cwd, source) and rollouts, in its own home and colony's hosts."""
        import sqlite3
        from . import board
        here = str(board.workdir(root).resolve())
        turns, open_ = {}, {}
        for home in [self.config_home(), *board.codex_homes().glob("*")]:
            if not (home / "state_5.sqlite").exists():
                continue
            try:
                db = sqlite3.connect(f"file:{home / 'state_5.sqlite'}?mode=ro", uri=True, timeout=1)
                try:
                    rows = db.execute("SELECT id, rollout_path FROM threads WHERE cwd = ? AND source NOT LIKE '%\"thread_spawn\"%'",
                                      (here,)).fetchall()
                finally:
                    db.close()
            except sqlite3.Error:
                continue
            for thread, rollout in rows:
                ended, still = self._worked(rollout)
                turns.update(ended)
                open_.setdefault(thread, []).append(still)
        # a conversation's open turn once: its newest (of two copies of it, the one read further), and none that another
        # copy has seen close (colony-codex's review)
        live = [max((o for o in opens if o[0] not in turns), key=lambda o: (o[1], o[2]), default=(None, 0, 0.0))[2] for opens in open_.values()]
        return sum(turns.values()) / 1000 + sum(live)

    IDLE_GAP = ClaudeCode.IDLE_GAP
    _worked_in = {}       # rollout -> (bytes read, {turn: ms} of turns ended, open turn's time, its latest, (its id, its start))

    @classmethod
    def _worked(cls, rollout):
        import re
        try:
            size = os.path.getsize(rollout)
        except (OSError, TypeError):
            return {}, (None, 0, 0.0)
        at, ms, open_, last, opened = cls._worked_in.get(rollout, (0, {}, 0.0, None, (None, 0)))
        if size < at:
            at, ms, open_, last, opened = 0, {}, 0.0, None, (None, 0)   # rewritten: read it afresh
        if size > at:
            with open(rollout, "rb") as fh:
                fh.seek(at)
                while True:
                    line, complete = read_line(fh, edges=512)
                    if not complete:                             # a line still being written waits
                        break
                    at = fh.tell()
                    if line is None:
                        continue
                    try:
                        if b'"event_msg"' in line and (b'"task_complete"' in line or b'"turn_aborted"' in line):
                            e = (json.loads(line).get("payload") or {})
                            if e.get("type") in ("task_complete", "turn_aborted"):
                                took = e.get("duration_ms")
                                if took is None and e.get("started_at") and e.get("completed_at"):
                                    took = (e["completed_at"] - e["started_at"]) * 1000
                                ms[e.get("turn_id") or f"{rollout}:{len(ms)}"] = took or 0
                                open_, last, opened = 0.0, None, (None, 0)
                                continue
                        if b'"event_msg"' in line and b'"task_started"' in line:
                            e = json.loads(line)
                            open_, last = 0.0, _stamp(e)
                            opened = ((e.get("payload") or {}).get("turn_id"), last)
                            continue
                        if last is not None:                              # within a turn still open
                            found = re.match(rb'\{"timestamp":\s*"([^"]+)"', line)
                            t = _stamp({"timestamp": found[1].decode()}) if found else 0
                            if t and 0 < t - last <= cls.IDLE_GAP:
                                open_ += t - last
                            last = max(last, t) if t else last
                    except (ValueError, KeyError, TypeError):
                        pass
            cls._worked_in[rollout] = (at, ms, open_, last, opened)
        return ms, (opened[0], opened[1], open_) if last is not None else (None, 0, 0.0)

    _turns = {}

    def transcript_steps(self, path, state):
        """PROVIDER: a Codex rollout: each model call's input is its token_count's last_token_usage (cached included);
        a shell call (exec, exec_command, shell) names its command in its input, matched to its output by call id. A
        forked helper's rollout first repeats its parent's history: that is skipped until the line announcing the
        child, so the parent's work isn't counted twice."""
        return _read_on(path, state, self._step)

    _CMD = re.compile(r'cmd\s*:\s*"((?:[^"\\]|\\.)*)"|"cmd"\s*:\s*"((?:[^"\\]|\\.)*)"|cmd\s*:\s*`([^`]*)`')

    @classmethod
    def _commands(cls, body):
        out = []
        for a, b, c in cls._CMD.findall(body or ""):
            try:
                out.append(json.loads(f'"{a or b}"') if (a or b) else c)
            except ValueError:
                out.append(a or b)
        if not out and body:
            try:
                j = json.loads(body)
                cm = (j.get("command") or j.get("cmd")) if isinstance(j, dict) else None
                if cm:
                    out.append(" ".join(cm) if isinstance(cm, list) else cm)
            except ValueError:
                pass
        return out

    @classmethod
    def _step(cls, row, st, out):
        kind, p = row.get("type"), row.get("payload") or {}
        if kind == "session_meta" and "cwd" not in st:
            st["cwd"] = p.get("cwd") or ""
            st["inherited"] = bool(p.get("forked_from_id"))
            out.append(("cwd", st["cwd"]))
            return
        if kind == "event_msg" and p.get("type") == "token_count":
            u = (p.get("info") or {}).get("last_token_usage") or {}
            if u.get("input_tokens") and not st.get("inherited"):
                out.append(("call", _stamp_of(row), u["input_tokens"]))
            return
        if kind != "response_item":
            return
        t = p.get("type")
        if st.get("inherited"):
            if t == "message" and p.get("role") == "developer" and "newly spawned child agent" in json.dumps(p.get("content")):
                st["inherited"] = False
            return
        if t in ("custom_tool_call", "function_call") and p.get("name") in ("exec", "shell", "exec_command", "local_shell"):
            pending = st.setdefault("pending", {})
            pending[p.get("call_id")] = cls._commands(p.get("input") or p.get("arguments") or "")
            while len(pending) > 50:
                pending.pop(next(iter(pending)))
        elif t in ("custom_tool_call_output", "function_call_output"):
            cmds = (st.get("pending") or {}).pop(p.get("call_id"), None)
            if cmds:
                o = p.get("output")
                n = _chars(o) if isinstance(o, (str, list)) else len(json.dumps(o)) if o else 0
                for c in cmds:
                    out.append(("tool", _stamp_of(row), "shell", c, n / len(cmds)))

    @classmethod
    def turn_started(cls, rollout):
        """When a rollout's last turn started, while it has not ended (task_complete, turn_aborted); else None. Read as
        it grows: its newest MiB first (all of it, only when that holds no turn's start or end: a helper's long tool
        output can push its start back that far), then only what was added since."""
        try:
            size = os.path.getsize(rollout)
            at, started = cls._turns.get(rollout, (0, None))
            if not at or at > size:
                at, started, seen = _turn_marks(rollout, max(0, size - (1 << 20)), None)
                if not seen and size > 1 << 20:
                    at, started, seen = _turn_marks(rollout, 0, None)
            elif at < size:
                at, started, _ = _turn_marks(rollout, at, started)
        except (OSError, TypeError):
            return None
        cls._turns[rollout] = (at, started)
        return started

    def waits_for_news(self, path):
        """PROVIDER: its sleep and wait_agent tools. The call is in the rollout as it begins and its output as it ends;
        a line typed meanwhile ended a 180 s sleep at once (0.180.0, Jan 1)."""
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - (1 << 18)))
                lines = f.read().split(b"\n")
        except (OSError, TypeError):
            return False
        waits = set()
        for line in lines:
            if b'"function_call' not in line:
                continue
            try:
                p = json.loads(line).get("payload") or {}
            except ValueError:
                continue
            if p.get("type") == "function_call" and p.get("name") in ("sleep", "wait_agent"):
                waits.add(p.get("call_id"))
            elif p.get("type") == "function_call_output":
                waits.discard(p.get("call_id"))
        return bool(waits)

    # Its own views that the agent may open (the subagent picker, "← for agents") are drawn as a choice, but they are
    # no question for the person: one is open while its heading is on screen with no prompt to type at below it.
    VIEWS = ("Select an agent to watch",)

    @staticmethod
    def _menu_text(screen):
        """Only a choice below the current composer, or in place of it, can take its Enter."""
        lines = screen.splitlines()
        box = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"^›(?!\s*\d+\.)", lines[i])), -1)
        return "\n".join(lines[box + 1:])

    def viewing(self, screen):
        import re
        lines = screen.splitlines()
        at = max((i for i, l in enumerate(lines) if any(v in l for v in self.VIEWS)), default=None)
        return at is not None and not any(re.match(r"^\s*›(?!\s*\d+\.)", l) for l in lines[at + 1:])

    def choice(self, screen):
        found = None if self.viewing(screen) else ClaudeCode.choice(self, self._menu_text(screen))
        if found:
            _, options, here = found
            # The goal preview can fill the pane. Its title is above the preview, far from the options.
            labels = [re.split(r"\s{2,}", o, maxsplit=1)[0] for o in options]
            if labels == ["Resume goal", "Leave paused"] and GOAL_RESUME.search(screen):
                return ["Resume paused goal?"], options, here
        return found

    choose = ClaudeCode.choose


# The questions a session asks as it starts, before any work: trusting its folder, confirming the permission
# mode it was started with, Remote Control, its hooks. Mid-work prompts (run this command?) are not these.
# Dec 14: Codex 0.177 asks "Trust this folder?" with its warning on the same line, and offers "Trust and continue".
TRUST_QUESTION = re.compile(r"(?:Quick safety check: )?(?:Is this a project you created or one you trust|"
                            r"Do you trust the contents of this directory|Trust this folder)\?(?: .*)?", re.I)
STARTUP_QUESTION = re.compile(r"(?:WARNING: Claude Code running in Bypass Permissions mode|"
                              # Dec 9: its warning grew a paragraph and a link, so the heading sits above the lines read
                              r"By proceeding, you accept all responsibility for actions taken while running in Bypass "
                              r"Permissions mode\.|"
                              r"Enable (?:Remote Control|full access|hooks)\?|Confirm (?:your )?approval mode\?)", re.I)


def starting(provider, screen, fresh=True):
    """The keys that answer a start-up question on screen so the session runs as it was set up: the option that
    begins with yes (or accept, allow, enable, continue, trust), never one that exits. Its folder's trust is
    answered whenever it's asked; the others only while the session is fresh (just started)."""
    import re
    found = provider.choice(screen)
    if not found:
        return None
    question, options, _ = found
    trust = any(TRUST_QUESTION.fullmatch(line) for line in question) or any(
        re.fullmatch(r"(?:Yes, I trust|Trust) this folder\.?|Trust and continue", option, re.I) for option in options)
    if not (trust or (fresh and any(STARTUP_QUESTION.fullmatch(line) for line in question))):
        return None
    yes = next((o for o in options if re.match(r"(yes|accept|allow|enable|continue|trust)\b", o.lower())), None)
    return provider.choose(screen, yes) if yes else None


# A tool's permission question mid-work ("Do you want to proceed?", "Do you want to make this edit to x?"). PROVIDER:
# Claude Code still asks a few in its bypass mode: a Bash command whose removals its parser can't rule out, a change to
# its own folders. Left unanswered, it blocks the request after two minutes.
PERMISSION = re.compile(r"\bdo you want to (?:proceed|make this edit|create|allow|run|delete|overwrite)\b", re.I)


# Codex's question on a conversation whose goal is paused, as it compacts or resumes: resume it, or leave it paused.
# PROVIDER: Codex. In a wide pane the centered dialog covers only part of the composer.
# Its heading and Goal: preview line up even when the left end of the composer is still visible.
GOAL_RESUME = re.compile(r"^[─━ \t]*Resume paused goal\?[─━ \t]*\n(?:[ \t]*\n)*(?:[› \t]*|[^\n]+[ \t]{2,})Goal:", re.M)


def paused_goal_choice(provider, found):
    return bool(isinstance(provider, Codex) and found and found[0] == ["Resume paused goal?"]
                and [o.split("  ", 1)[0] for o in found[1]] == ["Resume goal", "Leave paused"])


def keeping_goal(provider, screen):
    """The keys that answer 'Resume paused goal?' with 'Leave paused': a paused goal goes again only on purpose, by
    colony's continuation or the person, never by a question left on screen."""
    found = provider.choice(screen)
    if not paused_goal_choice(provider, found):
        return None
    return provider.choose(screen, found[1][1])


# PROVIDER: Claude Code. On a short console (a phone's 48 by 24) it cuts a long question's menu to the highlighted
# option, "↑ 20 more lines" under it (Dec 22: a lead waited there about 90 minutes in all). "tab to amend" is only
# under a tool's permission question, never under one the agent put to the person.
CLIPPED_YES = re.compile(r"\bdo you want to [^\n]*\n(?:[^\n]*\n){0,3}?[ \t]*❯ 1\. Yes[ \t]*\n\s*[↑↓] \d+ more lines?[^\n]*\n"
                         r"\s*[^\n]*\btab to amend\b[^\n]*\s*\Z", re.I)


def clipped_yes(provider, screen):
    """Whether a tool's permission question is on screen with only its highlighted plain Yes showing: choice() needs
    two options to tell a menu from the input box."""
    if not isinstance(provider, ClaudeCode):
        return False
    lines = screen.splitlines()
    return bool(CLIPPED_YES.search("\n".join(provider._menu_lines(lines, provider._box(lines))) + "\n"))


def approving(provider, screen):
    """The keys that answer a tool's permission question on screen for a project whose sessions the person set to do
    everything unasked (permissions "all"): "Yes, and don't ask again" where it's offered, so the same question
    doesn't come back (the person's word, 2026-11-06), else its plain Yes; never a question the agent put to the
    person (its menu offers to type or chat instead)."""
    if clipped_yes(provider, screen):
        return ["Enter"]
    found = provider.choice(screen)
    if not found:
        return None
    question, options, here = found
    if not PERMISSION.search(" ".join(question)) or any(re.match(r"(type something|chat about this)", o.lower())
                                                        for o in options):
        return None
    said = [o.strip().rstrip(".").lower() for o in options]
    yes = next((k for k, o in enumerate(said) if re.match(r"yes\b.*\bdon.t ask again\b", o)), None)
    yes = next((k for k, o in enumerate(said) if o == "yes"), None) if yes is None else yes
    if yes is None:
        return None
    return (["Down"] * (yes - here) if yes > here else ["Up"] * (here - yes)) + ["Enter"]


PROVIDERS = {"claude": ClaudeCode(), "codex": Codex()}


# --- The program facts colony rests on (R238) -----------------------------------------------------------------------
# How a program behaves, where colony's guidance, settings, holds or size limits rest on it. Six were found by accident
# from Nov 24, each after it had cost for weeks. Each has a probe here that needs no model where it can; the nightly
# maintenance check runs them (maintenance.facts), and a reading that changes is one note to colony's own agent. A new
# program starts as this list to fill in.
from dataclasses import dataclass


@dataclass(frozen=True)
class Fact:
    key: str                # its name in the record (facts.json in colony's home)
    program: str            # the program it is about (a key of PROVIDERS)
    says: str               # the fact, as colony rests on it
    rests: str              # what rests on it: a guide line, a setting, a hold, a size limit in code, by file and name
    source: str             # where it was found
    probe: str = ""         # the program's method that reads it now: (its reading, what it saw, in a line)
    expect: object = None   # the reading while it holds, as colony was built on it (until a reading is on record)
    unprobed: str = ""      # where nothing can read it: why


FACTS = (
    Fact("claude-hook-shown", "claude",
         "A hook's text reaches the agent whole up to 10,000 characters (hook_shown); past that, a 2,000-character "
         "preview and the path of a file with the rest.",
         "context.OUTPUT_BUDGET (9,000 bytes), within which cli._fit keeps each session start's and prompt's hook text "
         "and context.py each restoration; maintenance.start_texts",
         "R236 (230 of ~350 Claude lead starts got the preview, without the person's rules); 7b0541c",
         "probe_hook_shown", {"whole": True, "cut": True}),
    Fact("codex-hook-shown", "codex",
         "A hook's text reaches the agent whole up to 2,500 tokens, counted at 4 bytes a token (10,000 bytes, "
         "hook_shown); past that, cut to its start and end, the middle left out, the whole in a file. A hook's own "
         "additionalContextLimit (tokens) raises it.",
         "context.OUTPUT_BUDGET and cli._fit, as on Claude Code; hook_entries' additionalContextLimit for restoration",
         "R236 (Nov 27: a 9,274-character message cut at 416, .board/kept/production/mail-rereads.md); 7b0541c",
         "probe_hook_shown", {"whole": True, "cut": True}),
    Fact("codex-compaction", "codex",
         "Left alone, Codex compacts at 90% of its model's nominal window; told model_auto_compact_token_limit, it "
         "compacts there, mid-turn too.",
         "Codex.COMPACT_SHARE and compact_limit, passed by codex_remote.overrides and Codex.local_command; context.SOFT "
         "below it",
         "R230 (12% of Codex spending ran on to 90%); tests/test_codex_remote.py, the native compaction test",
         "probe_compaction", {"told": True, "at_88": False, "at_92": True}),
    Fact("codex-credits-run-on", "codex",
         "Past its usage limit, Codex runs on, drawing the person's credits, without asking.",
         "usage.stop_point and the `credits` setting: colony pauses what runs there at the limit itself",
         "R183 (it ran on, drawing credits, on Oct 31 and Nov 13-19)",
         unprobed="Billing on OpenAI's side, seen only when a week reaches its limit with credits on the account; "
                  "what colony's stop reads of it is codex-credits-reported."),
    Fact("codex-credits-reported", "codex",
         "Its rate-limit report says whether credits would carry it on: credits.hasCredits (has_credits in its "
         "transcripts).",
         "usage._credits and on_credits, which the credit stop reads (usage.stop_point)",
         "R183; R223 (Codex 0.174's app-server schema, Dec 4)",
         "probe_credit_report", {"credits": True, "hasCredits": True}),
    Fact("codex-start-controls", "codex",
         "Nothing in starting a thread or a turn keeps it within the subscription: no credit, spending or billing "
         "control on thread/start or turn/start.",
         "R223's hold on the one-reply and reserve-task exceptions (roadmap/R223.md, On hold)",
         "R223 (Codex 0.174's app-server schema, Dec 4)",
         "probe_start_controls", []),
    Fact("codex-repeated-count", "codex",
         "Where Codex repeats a token count (a run's last, at its end), it repeats the running total with it.",
         "tokens.py's ledger, jobs.py's job usage and turn_usage._codex_records, which skip a count whose running total "
         "is the last one's",
         "R191 (counted twice: 15% on a one-minute run)",
         "probe_repeated_count", {"same_total": True}),
)


class _StandIn:
    """A stand-in for a program's model API on this machine, for its probes: it keeps each request, (path, body), and
    answers with reply(path, n), n counting them: (status, content type, body)."""

    def __init__(self, reply):
        self.reply, self.requests = reply, []

    def __enter__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        stand = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stand.requests.append((self.path, body))
                status, kind, data = stand.reply(self.path, len(stand.requests))
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def _said(text):
    return dict(type="message", role="assistant", id="probe-message", content=[dict(type="output_text", text=text)])


def _responses(item, tokens=10):
    """One model step in the Responses API's stream: the item, and the conversation's size it reports."""
    events = [{"type": "response.created", "response": {"id": "probe"}},
              {"type": "response.output_item.done", "item": item},
              {"type": "response.completed", "response": {"id": "probe", "usage": {
                  "input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens}}}]
    return 200, "text/event-stream", "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()


def _strings(doc):
    """Every string in a parsed request."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from _strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from _strings(v)


def _probe_env(folder, drop, **extra):
    """This environment less what would point a probe's program at the person's own (its prefixes in drop), in a
    folder of its own: its home and temp."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    return dict(env, HOME=str(folder), TMPDIR=str(folder), **extra)


def _hook_texts(folder, sizes):
    """A text of each size (ASCII, so characters are bytes), each told apart from its first words, and a SessionStart
    hook printing each: ({size: text}, the hooks' entries)."""
    texts, hooks = {}, []
    for k, size in enumerate(sizes):
        text = (f"colony-probe-{k} " + " ".join(f"w{i:05d}" for i in range(size // 6 + 1)))[:size]
        (folder / f"hook-{k}.txt").write_text(text)
        texts[size] = text
        hooks.append({"hooks": [{"type": "command", "command": "cat " + shlex.quote(str(folder / f"hook-{k}.txt"))}]})
    return texts, hooks


def _hook_reading(requests, texts):
    """How much of each hook's text reached the program's requests, from its start: the smaller size whole, the larger
    cut short of whole."""
    kept = {}
    for size, text in texts.items():
        head, best = text[:16], 0
        for _, body in requests:
            try:
                found = list(_strings(json.loads(body)))
            except ValueError:
                continue
            for s in found:
                at = s.find(head)
                while at >= 0:
                    best = max(best, len(os.path.commonprefix([s[at:at + size], text])))
                    at = s.find(head, at + 1)
        kept[size] = best
    # Dec 10: the smaller hook arrived alone and the probe passed as though the larger hook had been cut.
    missing = [f"{size:,}" for size, count in kept.items() if not count]
    if missing:
        raise LookupError(f"no text from hook size(s) {', '.join(missing)} reached its {len(requests)} request(s)")
    small, large = sorted(kept)
    return ({"whole": kept[small] == small, "cut": kept[large] < large},
            f"of {small:,} characters, the first {kept[small]:,} reached the agent unbroken; of {large:,}, the first "
            f"{kept[large]:,}")


def claude_memory(root):
    """The index of what Claude Code's agent keeps for a project between conversations (the person's standing rules
    and why), where there is one: its folder is named after the folder it runs in. None elsewhere."""
    import re
    from . import board, lead
    try:
        places = [board.workdir(root), Path(root), lead.plan_root(root)]
    except Exception:
        places = [Path(root)]
    for place in places:
        index = PROVIDERS["claude"].config_home() / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(place)) / "memory" / "MEMORY.md"
        if index.exists():
            return index
    return None


# A colony module run as a command inside a project folder: `python -m` would import that folder's own colony first,
# and a project can be a checkout of colony itself (colony-codex), running its older code.
RUN_OWN = ("import runpy, sys; sys.path[:1] = [] if sys.path and sys.path[0] == '' else sys.path[:1]; "
           "runpy.run_module(sys.argv.pop(1), run_name='__main__', alter_sys=True)")


def own_module(module):
    """The command start for one of colony's own modules, imported from where colony is installed, whatever the folder."""
    return [sys.executable, "-c", RUN_OWN, module]


def _run(cmd, cwd=None, timeout=120):
    """A program's output, or "" if it fails or isn't there."""
    import subprocess
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _label(mid):
    """A model ID as its name: claude-sonnet-5-5 → Sonnet 5.5, claude-haiku-4-5-20251001 → Haiku 4.5."""
    import re
    parts = [p for p in mid.split("-")[1:] if not re.fullmatch(r"\d{8}", p)]
    words = [p for p in parts if not p.isdigit()]
    nums = [p for p in parts if p.isdigit()]
    return " ".join(w.capitalize() for w in words) + (" " + ".".join(nums) if nums else "")


def available(provider):
    """The models colony offers for a provider: those discovered on this machine, else those it knows of."""
    from . import board
    found = _discovered().get(key(provider))
    return [(m, label) for m, label, _ in found["models"]] if found and found["models"] else list(provider.models)


def efforts_of(provider, model):
    from . import board
    found = _discovered().get(key(provider)) or {}
    for m, _, efforts in found.get("models", []):
        if m == model:
            return efforts
    return [e[0] if isinstance(e, tuple) else e for e in provider.efforts_for.get(model, provider.efforts)]


def _discovered():
    from . import board
    path = board.home() / "bench" / "available.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def discover(force=False, run=None, calls=True, only=None, *, versions=None, changed_only=False):
    """Find the models each ticked, installed provider can run and keep them. calls=False reads only what each
    program keeps on disk (the daily check: no tokens); a provider whose list isn't on disk is then left as it
    was. Reuse version samples when supplied. Returns the providers that were looked at, or only those whose model
    rows changed with changed_only=True."""
    from . import board
    readings, looked, changed = {}, [], []
    for k, p in PROVIDERS.items():
        if only and k != only:
            continue
        if not usable(p) or not supplies(p, "discover"):
            continue
        ver = ("test" if run is not None else p.version() if versions is None else versions.get(k))
        catalog = {}
        if isinstance(p, Codex) and run is None:
            found, catalog = p.catalog_snapshot()
            if not found:
                continue
        elif run is None and not calls:
            found = p.catalog()
            if not found:
                continue
        else:
            found = p.discover(run) if run else p.discover()
        readings[k] = ver, found, catalog

    with board.board_lock("available-models"):
        have = _discovered()
        updated = {}
        for k, (ver, found, catalog) in readings.items():
            previous = have.get(k) or {}
            if catalog:
                prior = previous.get('catalog') or {}
                import re
                version = lambda value: tuple(map(int, re.findall(r'\d+', value or '')[:3]))
                writer = version(catalog.get('client_version'))
                prior_writer = version(prior.get('client_version') or previous.get('version'))
                same_source = not prior.get('source') or prior['source'] == catalog.get('source')
                same_identity = not prior.get('identity') or not catalog.get('identity') or prior['identity'] == catalog['identity']
                if same_source and same_identity and writer and prior_writer and writer < prior_writer:
                    continue             # an older still-running CLI overwrote the shared cache
            looked.append(k)
            if not found and k in have:
                continue
            # JSON arrays read back as lists, even when the provider supplies tuples.
            models = [[mid, label, list(efforts)] for mid, label, efforts in found] if found else found
            if models != previous.get("models"):
                changed.append(k)
            row = {"version": ver or previous.get("version", ver), "models": models}
            if catalog:
                row["catalog"] = catalog
            if row != {name: value for name, value in previous.items() if name != "at"}:
                updated[k] = {**row, "at": board.now()}
        if updated:
            board.save_json(board.home() / "bench" / "available.json", {**have, **updated})
    return changed if changed_only else looked


def installed(provider):
    """Whether its program is on this machine. A stand-in console command (tests, demos) stands for every one."""
    import os
    import shutil
    return bool(os.environ.get("COLONY_CONSOLE_CMD")) or shutil.which(provider.program) is not None


def missing(provider):
    """What to tell the person when a provider's program isn't here."""
    return f"{provider.label} isn't installed on this machine ({provider.site})"


def key(provider):
    return next(k for k, p in PROVIDERS.items() if p is provider)


def enabled(provider):
    """Whether the person has it on in Settings (all are, until they turn one off)."""
    from . import board
    on = board.registry()["settings"].get("providers")
    return on is None or key(provider) in on


def usable(provider):
    """On in Settings and installed: what colony offers for new projects and its default."""
    return enabled(provider) and installed(provider)


def unusable(provider):
    """Why a provider can't be chosen, in a line."""
    return missing(provider) if not installed(provider) else f"{provider.label} is off in colony's Settings"
DEFAULT = "claude"


def get(name, strict=False):
    """A provider by name; none named is the default. strict: an unknown name is an error, never quietly Claude Code
    (a consultation must know which family it's getting)."""
    if strict and name not in PROVIDERS:
        raise KeyError(name)
    return PROVIDERS.get(name or DEFAULT, PROVIDERS[DEFAULT])


def able(need):
    """The programs that can do what only some can (Provider.can), by key."""
    return [k for k, p in PROVIDERS.items() if need in p.can]


def beyond(root):
    """What another program can do and this project's own can't: [(need, what it does, that program's key)]."""
    mine = of(root).can
    return [(need, what[0], k) for k, p in PROVIDERS.items() for need, what in p.can.items() if need not in mine]


def of(root):
    """The provider a project's settings name, else the global one."""
    from . import board
    return get(board.project_settings(root)[0].get("provider") if root else board.registry()["settings"]["provider"])


def hand_hooks(provider):
    """Standalone helpers get the shell check alone. Console hooks would take their lead's mail."""
    return {"PreToolUse": [entry for entry in hook_entries(provider)["PreToolUse"]
                           if entry["hooks"][0]["command"].startswith("colony context --hook wait ")]}


def hook_entries(provider):
    """Restoration has its own output budget, separate from notes and tier briefings."""
    result = {event: [{"hooks": [{"type": "command", "command": command}]}]
              for event, command in provider.hooks.items()}
    for event in ('SessionStart', 'UserPromptSubmit'):
        hook = dict(type='command', command=f'colony context --hook restore --console {key(provider)}')
        if key(provider) == 'codex':
            hook['additionalContextLimit'] = 12_000
        result[event].insert(0, dict(hooks=[hook]))
    for event, entries in provider.tool_hooks.items():
        for matcher, command in entries:
            result.setdefault(event, []).append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
    return result

"""colony — one board for all of a person's long projects: each project's agent in its live console, what it
waits on them for, its roadmap, and their words to one project or many at once.

    colony track [PATH] [--private] put a project on the board (roadmap, notes, gates, delivery hooks); private,
                                    nothing of colony's enters its git history
    colony board [--port 8790] [--lan]  one page for all tracked projects, with each project's live console
    colony gate "QUESTION" [--item R4] [--why ...] [--default ...]   put a decision in the person's hands
    colony clip                     what is in play here, shared with the person: show, add, ask, say, off (colony clip -h)
    colony notes [R4]               open notes from the person (the hooks deliver them by themselves)
    colony noted ID "TEXT"          mark a note as acted on, with what was done
    colony vision [--history]       read this project's vision or its dated changes
    colony restart                  reload the board with its code as it is now (consoles keep running)
    colony stop                     end the board and every project console
    colony doctor [--tests]         is everything up and wired? what to do if not
    colony friction [--since DATE]  for developing colony: the friction on record in one list, read for shared causes
    colony projects                 every project on the board, its console state and latest line
    colony rename "NAME" [--why W]  change this project's own name on the board
    colony send NAME "TEXT" [--ask] a message to another project's agent; --ask expects an answer
    colony reply ID "TEXT"          answer a message
    colony mail [--project NAME]    a project's mail, in and out
    colony peek NAME [-n 30]        a project console's last lines
    colony tell NAME "TEXT"         send a message into a project's console, as the person would
    colony choose NAME "OPTION"     pick an option a project is showing (trust question, permission prompt)
    colony new NAME [--in DIR]      create a project, put it on the board, start its console
    colony close NAME [--cancel]    close a project safely: it lands its work, then comes off the board (files and
                                    conversation kept; colony track reopens it where it stopped)
    colony program NAME PROGRAM     move a project's own agent to another program at its next break (R189's trial):
                                    it writes a carry-over, then that program takes up its conversation
    colony archive NAME [--why W]   archive a project: its agent packages where it stands (ARCHIVE.md), then it
                                    comes off the board; reopened (colony track), its agent hears why
    colony nest [NAME [PROJECT...]] [--leave] [--vision --file PATH --words W --context C]
                                    nests: projects that share a purpose; a nest's shared vision is the why they serve
    colony consult R4 "QUESTION" --digest FILE   two fresh views at a decision costly to change
    colony settings [KEY VALUE] [--project NAME]   global options, or one project's own
    colony urls                     every address the board can be opened at
    colony remote [--check|--off]   the board from your own devices, anywhere, through Tailscale (no one else)
    colony backup [--now]           the nightly copy of colony, kept in the folder of `colony settings backup DIR`
    colony migrate --list | --pack DIR | --unpack ARCHIVE [--force]   carry colony to a fresh install: what it takes, in
                                    one archive, and back in place there as if it had just restarted
    colony bench [card MODEL | discover | fetch | key]   benchmark cards; discover asks each program its models;
                                    fetch pulls Artificial Analysis' free list (scores, cost per task, prices); key reads the key from stdin
    colony models [set TIER MODEL EFFORT | reset TIER]  this project's helper tiers (routine, step-up, chores, rote)
    colony turbo                    each program's pace this week, and what turbo is doing about it
    colony turbo --nothing          a project's answer to turbo's note: nothing worth doing; turbo waits for its roadmap to change
    colony turbo --lean PROGRAM     prefer a program for new helpers until its reset or limit (auto clears it)
    colony turbo --early PROGRAM    the person resets that program's week once it is used up: its builds go there now
                                    (--full: to 100%, where past its limit it would run on credits)

Run a project's commands from inside its folder.
"""
import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path


def _runnable(chosen):
    """Refuse a provider whose program isn't on this machine, before anything is made or wired."""
    from . import board, providers
    if not any(chosen.get(k) for k in ("provider", "model", "effort")) and any(
            providers.usable(p) for p in providers.PROVIDERS.values()):
        return
    p = providers.get(chosen.get("provider") or board.registry()["settings"]["provider"])
    if not providers.usable(p):
        raise SystemExit(f"colony: {providers.unusable(p)}; choose another with --provider"
                         + ("" if providers.installed(p) else ", or install it"))


def cmd_track(a):
    from . import board
    if not Path(a.path).expanduser().is_dir():
        print(f"colony: no folder {a.path}", file=sys.stderr)
        return 2
    chosen = {k: getattr(a, k) for k in board.PROJECT_KEYS if getattr(a, k, None)}
    _runnable(chosen)
    if a.name and a.name != Path(a.path).expanduser().resolve().name:   # a second project in this folder
        if not a.role:
            raise SystemExit('This folder already has an agent. Choose --role lead to switch its lead, or --role helper for an assigned helper.')
        try:
            root = board.sharing(a.path, a.name, chosen, role=a.role)
        except (ValueError, KeyError) as err:
            raise SystemExit(f"colony: {err}")
        print(f"{board.name_of(root)} is on the board, working in {board.workdir(root)}. Open it with: colony board")
        return 0
    if chosen:
        try:
            board.project_settings(Path(a.path).expanduser().resolve(), chosen)   # before wiring: the provider wires
        except KeyError as err:
            raise SystemExit(f"no such choice for {err}: colony settings shows the options")
    try:
        root = board.track(a.path, private=a.private)
    except ValueError as err:
        raise SystemExit(f"colony: {err}")
    print(f"{root.name} is on the board. Open it with: colony board")
    if board.is_private(root):
        for line in ["Private: colony's files stay out of its git history (listed in the repository's own .git/info/exclude)."] + board.exclude(root):
            print(line)
    return 0


def server():
    from . import board
    return board.scoped("board-server")


def _tmux_env():
    """tmux gives a new session the tmux server's environment, not ours: pass on what the board needs."""
    keep = ("COLONY_BOARD_HOME", "COLONY_SECRETS_HOME", "COLONY_CONSOLE_CMD", "PYTHONPATH", "PATH")
    return [x for k in keep if os.environ.get(k) for x in ("-e", f"{k}={os.environ[k]}")]


def _lan(a):
    from . import board
    return a.lan or (board.registry()["settings"]["lan"] and not a.local)


# Who the board answers, said the same by colony urls and colony doctor (and the README and the start script): this
# machine only unless asked, the person's phone through Tailscale or the Claude app. The person, Oct 28: "No: this
# machine only; the phone through Tailscale or the Claude app".
# A restart repeats how the running board was started: `colony board --lan` only says it is already running, and the
# lan setting was never read again. `colony settings lan on` saves the reach that the restart then takes up.
MACHINE_ONLY = ("this machine only; from your phone, Tailscale (colony remote, with HTTPS); "
                "colony settings lan on, then colony restart, opens it to your home network")


def _reach(lan, private, port):
    """Who the running board answers, in a line."""
    if private:
        return f"this machine and your own devices through Tailscale (http://{private}:{port}/), not the home network"
    return "this machine and every device on your home network (--lan)" if lan else MACHINE_ONLY


def _server_args(a):
    return ["--port", str(a.port)] + (["--lan"] if _lan(a) else ["--local"])


def _answers(port):
    """Is this board, not some other program, answering on the port?"""
    from . import board
    import urllib.request
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/status", headers={"Host": f"127.0.0.1:{port}"})
        return json.loads(urllib.request.urlopen(req, timeout=3).read()).get("board") == str(board.home())
    except Exception:
        return False


def _free(port, lan):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0" if lan else "127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _launch(args):
    """Start the board's server in its tmux session and wait until it answers; if it doesn't, say why."""
    from . import board
    log = board.home() / "server.log"
    log.write_text("")
    cmd = " ".join([shlex.quote(sys.executable), "-m", "colony", "board", "--foreground", *args])
    # Started from the board's own folder: from ~, a clone at ~/colony would shadow the installed package.
    subprocess.run(["tmux", "new-session", "-d", "-s", server(), "-c", str(board.home()), *_tmux_env(),
                    f"{cmd} 2>&1 | tee -a {shlex.quote(str(log))}"], check=True)
    port = args[args.index("--port") + 1]
    for _ in range(40):
        if _answers(port):
            return True
        if subprocess.run(["tmux", "has-session", "-t", server()], capture_output=True).returncode != 0:
            break
        time.sleep(0.25)
    subprocess.run(["tmux", "kill-session", "-t", server()], capture_output=True)
    print(f"colony: the board did not start on port {port}:\n" + "\n".join(log.read_text().splitlines()[-8:]),
          file=sys.stderr)
    return False


SIGN_IN = {"claude": "run `claude`, then `/login`", "codex": "run `codex login`"}


def first_program(run=None, ask=None):
    """A fresh install's default program, settled before the board starts (R125, P1): whichever is signed in,
    checked by its status and one tiny real call. Returns (key or None, lines to print). None: nothing can run a
    project, so the board doesn't start. Only a sign-out stops it: a signed-in program that doesn't answer just now (a
    usage limit, the network) is still chosen, with its own reason said."""
    from . import providers
    here = {k: p for k, p in providers.PROVIDERS.items() if providers.installed(p)}
    seen, lines = {}, []
    for k, p in here.items():
        if p.signed_in(run) is False:
            seen[k] = dict(ok=False, code="authentication", reason=f"{p.label} isn't signed in.")
        else:
            seen[k] = p.answers(run)
    signed = [k for k, s in seen.items() if s.get("code") != "authentication"]
    out = lambda k: f"{here[k].label} isn't signed in: {SIGN_IN.get(k, 'sign in to it')}, then run ~/colony/start again."
    if not signed:
        return None, [out(k) for k in here]
    elif len(signed) == 1 or ask is None:
        key = "claude" if "claude" in signed else signed[0]
    else:
        names = " or ".join(f"{k} ({here[k].label})" for k in signed)
        said = (ask(f"Both are signed in. Which should projects run on by default, {names}? [{signed[0]}] ") or "").strip().lower()
        key = next((k for k in signed if said and (k.startswith(said) or here[k].label.lower().startswith(said))), signed[0])
    if seen[key].get("ok") is False:
        lines.append(f"{here[key].label} is signed in but didn't answer just now: {seen[key]['reason']} The board starts; "
                     f"projects run once {here[key].label} answers.")
    lines.append(f"Projects run on {here[key].label} by default (colony settings provider changes it).")
    return key, lines


def cmd_board(a):
    """The board runs in its own tmux session, so it outlives the terminal that started it and an agent can
    restart it; --foreground runs it here instead."""
    from . import board, handover
    if getattr(a, "check_hosted", False):
        from . import hosted_setup
        print(hosted_setup.report())
    notice = handover.RESTORE_NOTICE + " Use Checked, resume on the board or `colony resume --restored`."
    if not a.foreground and subprocess.run(["tmux", "has-session", "-t", server()], capture_output=True).returncode == 0:
        print("the board is already running (colony urls shows where; colony restart reloads it)")
        if board.restore_held():
            print(notice)
        return 0
    held = handover.started()                    # before setup or any watcher can run
    if held:
        print(notice)
    fresh = not (board.home() / "board.json").exists()
    if fresh and not held and not a.foreground:
        # a new install: the program and its sign-in are settled here, before the board starts (R125); never again
        # after, so a lapse later raises the board's sign-in notice rather than switching programs
        key, lines = first_program(ask=input if sys.stdin.isatty() else None)
        for line in lines:
            print(line)
        if not key:
            return 1
        board.set_setting("provider", key)
    settled = board.settle_provider()            # the default runs on a program that is here
    if settled:
        print(settled)
    if a.foreground:
        board.serve(a.port or 8790, lan=_lan(a))
        return 0
    saved = board.home() / "server.json"
    # The port asked for, else the one it had last time, else 8790; if another program holds it, the next free one.
    old = json.loads(saved.read_text()) if saved.exists() else []
    wanted = a.port or (int(old[old.index("--port") + 1]) if "--port" in old else 8790)
    a.port = next(p for p in range(wanted, wanted + 100) if _free(p, _lan(a)))
    if a.port != wanted:
        print(f"port {wanted} is taken by another program; using {a.port}")
    board.home().mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(_server_args(a)))
    if not _launch(_server_args(a)):
        return 1
    print(f"the board is running (tmux session {server()}); open it at:")
    for u in board.urls(a.port, lan=_lan(a)):
        print(f"  {u}")
    if fresh and not held:
        print("Add your first project on the board to begin.")
    return 0


def cmd_resume(a):
    from . import handover
    print("Restored colony checked; automatic work can resume." if handover.resume_restored()
          else "This colony is not waiting for a restore check.")
    return 0



def cmd_urls(a):
    """Every address the running board can be opened at: as it was started (board.reach), whatever the lan setting
    says now."""
    from . import board
    saved = board.home() / "server.json"
    args = json.loads(saved.read_text()) if saved.exists() else []
    port = int(args[args.index("--port") + 1]) if "--port" in args else a.port
    lan = board.reach()
    private = board.registry()["settings"].get("tailscale")
    print(f"On this machine:      http://127.0.0.1:{port}/")
    for u in (board.urls(port, lan=True)[1:] if lan and not private else []):
        print(f"From your network:    {u}")
    if private:
        print("From your network:    refused while remote access is on: your devices reach it through Tailscale")
    elif not lan and board.reach(saved=True):
        print("From your network:    off until colony restart, which opens it to your home network as now set")
    elif not lan:
        print(f"From your network:    off: {MACHINE_ONLY}")
    if private:
        for url in board.urls(port, lan=False):
            if url.startswith("https://"):
                print(f"From anywhere:        {url}   (your devices on Tailscale, and no one else)")
        print(f"From anywhere:        http://{private}:{port}/   (your devices on Tailscale, and no one else)")
    else:
        print("From anywhere:        off (colony remote sets it up through Tailscale: your devices only)")
    from . import providers
    # PROVIDER: each program's own app: Claude Code's Remote Control, Codex's pairing with ChatGPT (as last recorded:
    # listing addresses never makes a pairing code)
    enabled = [p for p in board.projects(board.registry()) if p.exists() and board.project_settings(p)[0]["remote"]]
    if any(providers.key(providers.of(p)) == "claude" for p in enabled) and providers.installed(providers.get("claude")):
        print("From anywhere:        the Claude app for Claude Code projects with Universal Remote on")
    mine = [p for p in enabled if providers.key(providers.of(p)) == "codex"]
    if mine:
        from . import codex_remote
        paired = [p.name for p in mine if codex_remote.pairing_choice(p) == "paired"]
        print(f"From anywhere:        the ChatGPT app, for each Codex project paired with it ("
              + (", ".join(paired) if paired else "none paired yet: a project's Settings connects it") + ")")
    return 0


def cmd_voice(a):
    """Replies read aloud in a natural voice made on this machine (Kokoro): --setup installs it, once."""
    from . import voice
    if a.setup:
        voice.setup()
        return 0
    print("Kokoro: " + ("ready; Chat reads replies in its voice" if voice.ready() else
                        "not installed; Chat uses the phone's own voice. `colony voice --setup` installs it (about 500 MB)"))
    return 0


def cmd_cloud(a):
    from . import cloud
    return cloud.main(a)


def cmd_backup(a):
    """The nightly copy of colony (colony/backup.py): where it stands, or --now, one made. The folder is the `backup`
    setting (colony settings backup DIR, or Settings → Backup)."""
    from . import backup
    if a.now:
        if not backup.chosen():
            raise SystemExit("colony: no folder is chosen for the copy: colony settings backup DIR")
        try:
            os.nice(10)                                # a copy runs behind the consoles and the board
        except OSError:
            pass
        return backup.run()
    print(backup.line())
    return 0


def cmd_migrate(a):
    """Carry colony to a fresh install under the same username (colony/migrate.py): --list what a pack takes, --pack it
    into one archive, --unpack it on the new machine."""
    from . import migrate
    if a.into_colony:
        return migrate.into_colony()
    if a.list:
        migrate.listing()
    elif a.pack:
        migrate.pack(a.pack)
    else:
        migrate.unpack(a.unpack, force=a.force)
    return 0


def cmd_remote(a):
    """The board from the person's own devices, anywhere, through Tailscale; --off undoes it; --check says where it stands."""
    from . import board, tailscale
    st, settings = tailscale.status(), board.registry()["settings"]
    port = _running_port(a.port)
    if a.check:
        print(f"Tailscale: {'not installed' if not st['installed'] else 'connected as ' + st['name'] if st['running'] else 'not connected'}")
        private = settings.get("tailscale")
        print("The board through it: " + (f"http://{private}:{port}/" if private else "off"))
        return 0
    if a.off:
        before = settings.get("tailscale_lan_before")
        if before is not None:
            board.set_setting("lan", "on" if before else "off")
            _saved_reach(before)
        # The guard stays on until the board runs with the reach it had before: no moment answers the home network
        # by accident. If the restart fails, remote access stays on.
        restarted = _restart_board()
        if restarted.returncode:
            print("The board didn't restart, so remote access stays on: " + (restarted.stdout + restarted.stderr).strip()[-400:])
            return restarted.returncode
        reg = board.registry()
        reg["settings"]["tailscale"], reg["settings"]["tailscale_lan_before"] = "", None
        board.save_registry(reg)
        print("Remote access is off; the board answers as it did before.")
        return 0
    if not st["installed"]:
        print(tailscale.INSTALL)
        return 1
    if not (st["running"] and st["name"]):
        print(tailscale.LOGIN)
        return 1
    if not settings.get("tailscale"):            # what's running now, to put back with --off
        saved = board.home() / "server.json"
        running = json.loads(saved.read_text()) if saved.exists() else []
        reg = board.registry()
        reg["settings"]["tailscale_lan_before"] = "--lan" in running if running else bool(settings["lan"])
        board.save_registry(reg)
    board.set_setting("tailscale", st["name"])
    board.set_setting("lan", "on")              # it listens beyond this machine, and answers only your devices
    _saved_reach(True)
    restarted = _restart_board()
    from . import serving
    secure = serving.ensure_board(port)
    print(f"The board is reachable from your own devices, anywhere: " + (f"{secure} (or " if secure else "")
          + f"http://{st['name']}:{port}/" + (")" if secure else f" (or http://{st['ip']}:{port}/)")
          + "\nOpen it with the Tailscale app connected. Nothing is public: only devices "
          "logged in to your Tailscale account reach it, and the open home network no longer does."
          + ("" if secure else f"\nHTTPS: {serving.ready() or serving.trouble or 'not served yet'}."))
    if restarted.returncode:
        print("The board didn't restart cleanly: " + (restarted.stdout + restarted.stderr).strip()[-400:])
    return restarted.returncode


def _restart_board():
    return subprocess.run([sys.executable, "-m", "colony", "restart"], capture_output=True, text=True)


def _saved_reach(lan):
    """The running board's saved start: answering the home network or only this machine, for the next restart."""
    from . import board
    saved = board.home() / "server.json"
    if saved.exists():
        args = [x for x in json.loads(saved.read_text()) if x not in ("--lan", "--local")]
        saved.write_text(json.dumps(args + ["--lan" if lan else "--local"]))


def _settle_reach(key):
    """`colony settings lan on|off`, said in so many words, is how the board answers from its next restart, even
    where the setting already said so and the board was started otherwise (--local): `colony urls` tells the person
    to do just that."""
    from . import board
    if key == "lan":
        board.save_reach(board.registry()["settings"]["lan"])


def _running_port(default):
    from . import board
    saved = board.home() / "server.json"
    args = json.loads(saved.read_text()) if saved.exists() else []
    return int(args[args.index("--port") + 1]) if "--port" in args else default


def cmd_stop(a):
    """End the board and every project console this board started, and nothing else. --still: each
    project lands its work first and the Codex app hosts stop too, for a copy of colony's folders (R127)."""
    from . import board, console

    def named():
        return [server()] + [console.session_name(p) for p in board.projects()]

    def sessions():
        board.stopped_path().write_text(board.now())        # said before it ends, so nothing starts it again
        names = named()
        ended = [n for n in names if subprocess.run(["tmux", "kill-session", "-t", n], capture_output=True).returncode == 0]
        print(f"stopped {len(ended)} session(s): {', '.join(ended) or 'none were running'}")
    if getattr(a, "still", False):
        from . import handover
        return handover.stop_still(sessions, wait=int(a.wait * 60), sessions=named())
    sessions()
    return 0


def cmd_move(a):
    """Move a project to another folder (default ~/Colony/projects/NAME): it lands its work, moves, and resumes there
    with everything colony keeps about it re-pointed (R127)."""
    from . import handover
    root = _project(a.name)
    dest = Path(a.to).expanduser() if a.to else Path.home() / "Colony" / "projects" / root.name
    return handover.move(root, dest, sure=a.yes, wait=int(a.wait * 60))


def cmd_restart(a):
    """Reload the board with its code as it is now. Project consoles keep running."""
    from . import board
    saved = board.home() / "server.json"
    args = json.loads(saved.read_text()) if saved.exists() else []
    args = [x for x in args if x != "--no-monitor"]      # saved by an older colony, whose watcher could be left off
    if "--port" not in args:
        print("colony: the board has not been started here yet: colony board", file=sys.stderr)
        return 1
    subprocess.run(["tmux", "kill-session", "-t", server()], capture_output=True)
    for _ in range(20):                   # let the old server let go of the port
        if not _answers(args[args.index("--port") + 1]):
            break
        time.sleep(0.25)
    if not _launch(args):
        return 1
    from . import autostart
    if autostart.on() and not autostart.keeping():          # turned on before the look each minute was built
        autostart.turn(True)
    print("the board restarted; consoles were not touched")
    return 0


def cmd_friction(a):
    """The friction on record, as one list (R158): every project's from colony's own project, else this project's.
    No model is called; the reading is the caller's."""
    from . import board, warning_signs as ws
    root, own = Path(board.root_of()), board.colony_project()
    since = ws.stamp(a.since + "T00:00:00+00:00") if a.since else time.time() - ws.FRICTION_DAYS * 86400
    if since is None:
        raise SystemExit("--since takes a date, as 2026-11-01.")
    everything = own is not None and root.resolve() == own.resolve()
    print(ws.friction_text(ws.friction(None if everything else [root], since), since, None if everything else root.name))
    if everything:
        from . import mail, trends
        print("\n" + trends.text(since))
        if ideas := mail.open_ideas(root):
            print(mail.render(ideas, "\nOpen Dev ideas (separate from friction). Answer each with colony reply ID:"))


def cmd_doctor(a):
    """Is everything up and wired? Prints what is wrong and what to do; exit 1 if anything is."""
    if getattr(a, "hosted", False):
        from . import hosted_setup
        print(hosted_setup.report())
        return 1  # No verified account backend in this release.
    from . import board, console, providers
    import urllib.request
    problems = []
    here = [p for p in providers.PROVIDERS.values() if providers.installed(p)]
    for p in providers.PROVIDERS.values():
        print(f"{'ok  ' if p in here else 'note'}  {p.label} ({p.program}) {'installed' if p in here else 'not installed'}"
              + ("" if providers.enabled(p) else "; off in colony's Settings"))
        # what it does its own way and what it leaves to colony's default, read off its code (Provider)
        shapes = providers.shapes(p)
        left = [n for n, how in shapes if how == "colony's default"]
        print(f"      {p.label} supplies {sum(how == 'its own' for _, how in shapes)} of {len(shapes)} shapes"
              + (f"; colony's default for {', '.join(left)}" if left else ""))
        problems += [f"{p.label} doesn't supply {n}, which every program must (providers.Provider)"
                     for n, how in shapes if how == "missing"]
    for p in here:
        trouble = providers.enabled(p) and p.sandbox_problem()
        if trouble:
            problems.append(trouble)
    if not here:
        problems.append("no agent program is installed: Claude Code (https://claude.com/claude-code) or Codex "
                        "(https://developers.openai.com/codex)")
    saved = board.home() / "server.json"
    args = json.loads(saved.read_text()) if saved.exists() else []
    port = args[args.index("--port") + 1] if "--port" in args else "8790"
    if _answers(port):
        print(f"ok    board answers on port {port}: "
              + _reach(board.reach(), board.registry()["settings"].get("tailscale"), port))
    else:
        problems.append(f"the board does not answer on port {port}: colony board, or colony restart"
                        + ("" if _free(int(port), False) else " (another program holds that port: colony stop, then colony board)"))
    from . import repair
    access = repair.state()
    if access['enabled']:
        if access['state'] == 'ready':
            print('ok    native Colony repair access: paired (cached status; Settings → Colony repair access)')
        else:
            problems.append('Colony repair access: ' + access['message'] + ' Settings → Colony repair access')

    for p in board.projects():
        if not p.exists():
            problems.append(f"{p}: the folder is gone; remove it from {board.home() / 'board.json'}")
            continue
        if not providers.installed(providers.of(p)):
            problems.append(f"{p.name}: {providers.missing(providers.of(p))}; install it, or choose another: "
                            f"colony settings --project {p.name} provider NAME")
        elif not (providers.of(p).wired(board.workdir(p), private=True) if board.is_private(p)
                  else providers.of(p).wired(board.workdir(p))):
            problems.append(f"{p.name}: its board wiring is missing; colony track {p} restores it")
        else:
            print(f"ok    {p.name}: wired; console {console.snapshot(p, lines=1)['state']}")
            if providers.key(providers.of(p)) == "codex":
                from . import codex_remote
                trouble = codex_remote.remote_problem(p, board.project_settings(p)[0])
                if trouble:
                    problems.append(f"{p.name}: no app access: {trouble}")
    try:
        from . import intelligence
        trouble, notes, summary = intelligence.health()
    except Exception as err:                 # the model data never stops the doctor
        trouble, notes, summary = [], [f"couldn't be read ({err.__class__.__name__}: {err})"], None
    if summary and not trouble:
        print(f"ok    model data: {summary}")
    for note in notes:
        print(f"note  model data: {note}")
    problems += [f"model data: {t}" for t in trouble]
    from . import turbo
    for k, p in providers.PROVIDERS.items():
        if providers.usable(p):
            print(f"note  turbo: {turbo.line(k)}")
    from . import serving
    if board.registry()["settings"].get("tailscale"):
        why = serving.ready()
        secure = not why and serving.ensure_board(_running_port(8790))
        print(f"ok    https: {secure}" if secure else f"note  https: {why or serving.trouble or 'the board is not served yet'}")
    from . import autostart
    if autostart.available():
        print(f"{'ok  ' if autostart.on() else 'note'}  colony "
              + ("starts with the machine" + ("" if autostart.lingers() else ", once you log in") if autostart.on()
                 else "doesn't start with the machine: Settings › Start with the machine (colony settings autostart on)"))
    from . import lingering
    try:
        behind = lingering.left()
    except Exception:
        behind = []                                # what's left behind is a note: its trouble hides nothing else
    for g in behind:                               # what consoles that have ended still run (no tokens: /proc)
        whose = f"{g['root'].name}'s agent is told once" if g["root"] else "no project on the board: Stop it under Left running on Projects"
        print(f"note  left running by an ended console: {board.short(' '.join(g['what'].split()), 70)}"
              + (f" and {g['more']} more" if g["more"] else "") + f" ({g['rss'] // 2**20} MB"
              + (f", {', '.join(g['ports'])}" if g["ports"] else "") + f"; {whose})")
    if a.tests:
        home = Path(__file__).resolve().parent.parent
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_board", "tests.test_selection", "tests.test_effort", "tests.test_codex_remote", "tests.test_vision", "tests.test_context", "tests.test_catalog", "tests.test_catalog_freshness", "tests.test_lead", "tests.test_continuation", "tests.test_turbo"], cwd=home,
                           capture_output=True, text=True)
        (print("ok    the test suite passes") if r.returncode == 0
         else problems.append("the test suite fails:\n" + r.stderr[-1500:]))
    for pr in problems:
        print("PROBLEM " + pr)
    return 1 if problems else 0


class _InOrder(argparse.Action):
    """A gate's options and what is said for and against each, kept in the order given: a --for or --against speaks to
    the --option before it."""
    def __call__(self, parser, ns, value, flag=None):
        ns.weighed = [*(getattr(ns, "weighed", None) or []), (self.dest, value)]
        if self.dest == "option":
            ns.option = [*ns.option, value]


def _sides(a):
    """{option: {"for", "against"}} from the order the flags came in."""
    sides, at = {}, None
    for kind, value in getattr(a, "weighed", None) or []:
        if kind == "option":
            at = value.strip()
            continue
        word = "for" if kind == "speaks_for" else "against"
        if at is None:
            raise ValueError(f"--{word} speaks to the --option before it: give the option first.")
        if word in sides.setdefault(at, {}):
            raise ValueError(f"\"{at}\" already has its --{word}: say it once, after its --option.")
        sides[at][word] = value
    return sides


def cmd_gate(a):
    from . import board
    root = board.root_of()
    if a.withdraw:                       # it no longer applies: off the person's list, as the agent's own record
        try:
            board.withdraw_gate(root, a.withdraw, a.question)
        except StopIteration:
            print(f"no gate {a.withdraw}", file=sys.stderr)
            return 2
        except ValueError as err:
            print(str(err), file=sys.stderr)
            return 2
        print(f"gate {a.withdraw} withdrawn: {a.question}")
        return 0
    if a.answered:                       # the person settled it in conversation: record it, and it stops waiting
        try:
            if a.consult or a.points:
                raise ValueError("An answered gate already has its consultation and points; do not replace them.")
            if a.default:
                raise ValueError("A default goes with a new gate's question, not an answer.")
            decisions = {}
            for value, ids in (("accept", a.accept), ("reject", a.reject)):
                for ident in ids:
                    if ident in decisions:
                        raise ValueError("Give each consultant point exactly one decision.")
                    decisions[ident] = value
            text = a.question + (f"\nReading: {a.context.strip()}" if a.context and a.context.strip() else '')
            board.answer_gate(root, a.answered, text, tell=False, decisions=decisions or None)
        except StopIteration:
            print(f"no gate {a.answered}", file=sys.stderr)
            return 2
        except ValueError as err:
            print(str(err), file=sys.stderr)
            return 2
        print(f"gate {a.answered} answered: {a.question}")
        return 0
    try:
        if a.accept or a.reject:
            raise ValueError("Use --answered to record the person's point decisions.")
        if bool(a.consult) != bool(a.points):
            raise ValueError("Use --consult ID and --points FILE together.")
        points = json.loads(sys.stdin.read() if a.points == "-" else Path(a.points).read_text()) if a.points else None
        from . import inbox
        a.question = board.one_question(a.question, "The gate's question")      # R199: the reason it needs them
        link = board.link_given(root, a.open)
        words = (a.question, a.why, a.told or "", a.default or "", *a.option)     # what its card opens from (R235)
        checked = board.link_check(root, link, *words)
        if checked and checked[0]:
            raise ValueError(checked[1])
        gate = board.add_gate(root, a.question, a.item, a.why, consultation=a.consult, points=points, when=a.when, link=link,
                              default=a.default, options=a.option, recommended=a.recommended, reframes=a.reframes,
                              sides=_sides(a), because=a.because or "",
                              told=a.told or "", by=inbox.moment(a.by, end=True) if a.by else None,
                              rise=inbox.window(a.rise) if a.rise else None,
                              not_before=inbox.moment(a.not_before) if a.not_before else None)
    except (ValueError, OSError) as err:
        print(str(err), file=sys.stderr)
        return 2
    gid = gate["id"]
    if checked:                          # up, but its address may not open from the person's phone: said at once
        print(board.link_check(root, link, *words, redo=f"ask it again (colony gate --reframes {gid})")[1])
    board.turn_gate(root, gid)           # this turn's question in Chat, if it asks one, is this decision
    if a.reframes:                       # the old question comes off their list: this one says it whole
        try:
            board.withdraw_gate(root, a.reframes, f"Asked again as {gid}, with what it was missing")
        except (StopIteration, ValueError):
            pass
    if a.when and next(g for g in board.gates(root) if g["id"] == gid).get("waits_for"):
        print(f"gate {gid} waits until {a.when} starts, off the person's list; carry on meanwhile")
        return 0
    # A default never stands by itself (the person's word, 2026-11-11): the gate is theirs until they answer it.
    skipped = (" Its default is shown to them to take in a tap; it does not stand by itself, so the gate waits for "
               "their answer. If one answer is plainly best, the choice is yours, not theirs: take it, say so, and "
               f"withdraw this gate (`colony gate --withdraw {gid} \"taken\"`)." if gate.get("default") else "")
    if gate.get("by"):
        by = board.epoch(gate["by"])
        skipped += (f" Due {inbox.day(by)}: it leads their Inbox from {inbox.day(by - (gate.get('rise') or inbox.RISE))}. "
                    "Nothing happens by itself at the deadline: the answer is still theirs.")
    if gate.get("from") and board.epoch(gate["from"]) > board.epoch(board.now()):
        print(f"gate {gid} is dated from {inbox.day(board.epoch(gate['from']))}: off the person's list until then; carry on "
              f"meanwhile.{skipped}")
        return 0
    from . import lead, continuation
    # Only the member at work on the gate's item hears of it, on its next turn: no one is woken for it.
    job = lead.info(root)['assignments'].get(a.item) if a.item else None
    owner = Path(job['owner']) if job and job['state'] in continuation.ASSIGNMENT_ACTIVE else None
    if owner and owner != Path(root).resolve() and owner.exists():
        board.add_note(owner, None, f"Costly decision for {a.item}: {a.question}. Reason: {a.why}. "
                       f"Gate {gid} is owned by {root.name}; keep work affected by it stopped.", author='colony', quiet=True)
    continuation.tick(root, forced_hold='blocking decision')
    if len(gate.get("options") or []) > 1 and not gate.get("sides"):
        # the card is all they read (R186): of 125 decisions in two weeks, 45 drew a reply and no choice
        skipped += (" The person answers from this card alone, often without reading Chat, and its options say nothing "
                    "for or against them. Unless the choice is plain from the card's own words, ask it again whole: "
                    f"colony gate \"the question\" --reframes {gid} --why \"the situation: what brought it up, what "
                    "depends on it\" --option \"A\" --for \"what speaks for it\" --against \"what it costs or risks\" "
                    "(each option so) --recommended \"A\" --because \"why A over the others\".")
    print(f"gate {gid} is waiting on the person; do not proceed on it until the answer arrives as a note.{skipped} "
          + board.opens_line(root, link, a.question, a.why, a.told, a.default, *a.option, decision=True))
    return 0


def cmd_hand(a):
    """Start a handed helper, amend its brief, or stop it."""
    from . import board, hand
    if a.start:
        root = board.root_of()
        if not (root / ".board").is_dir():
            print("not in a project on the board", file=sys.stderr)
            return 2
        from . import providers
        mine = not a.blind and a.program and a.program == providers.key(providers.of(root))
        said, started = hand.begin(root, a.start, "" if mine else sys.stdin.read(), os.getcwd(), a.worktree,
                                   a.description, program=a.program, asked=a.why or "", blind=a.blind,
                                   needs=a.needs)
        print(said, file=sys.stdout if started else sys.stderr)
        return 0 if started else 1
    if a.tell:
        said, queued = hand.tell(board.root_of(), *a.tell, now=a.now)
        print(said, file=sys.stdout if queued else sys.stderr)
        return 0 if queued else 1
    try:
        print(hand.stop(board.root_of(), a.stop, a.why))
    except KeyError:
        print(f"no handed job {a.stop} in this project", file=sys.stderr)
        return 2
    return 0


def cmd_job(a):
    """The agent's word on how a helper job turned out (R191)."""
    from . import board, jobs
    try:
        print(jobs.say(board.root_of(), a.id, a.outcome, by=a.by, item=a.item, why=a.why or "", note=a.note))
    except (KeyError, ValueError) as err:
        print(err.args[0], file=sys.stderr)
        return 2
    return 0


def cmd_jobs(a):
    """The project's helper jobs: what each cost, its time and how it turned out; for one item, its whole cost."""
    from . import board, jobs
    print(jobs.trial_reading() if a.trial else jobs.report(board.root_of(), a.item, days=a.days))
    return 0


def cmd_consult(a):
    """Consult two fresh models from different families at a decision costly to change; or record which of their
    points the person accepted; or show a consultation again."""
    from . import board, consult
    root = board.root_of()
    if a.adopt:
        try:
            consult.adopt(root, a.adopt, a.decision + (f"\nReading: {a.context.strip()}" if a.context and a.context.strip() else ''),
                          by_agent=a.by_agent)
        except KeyError:
            print(f"no consultation {a.adopt}", file=sys.stderr)
            return 2
        except ValueError as err:
            print(str(err), file=sys.stderr)
            return 2
        print(f"recorded for {a.adopt}: {a.decision}")
        return 0
    if a.show:
        rec = next((r for r in consult.records(root) if r["id"] == a.show), None)
        if not rec:
            print(f"no consultation {a.show}", file=sys.stderr)
            return 2
        print(consult.report(rec))
        return 0
    if not a.question or not a.digest:
        raise SystemExit("colony consult DECISION \"QUESTION\" --digest FILE (- for stdin)" + (
            "; round two takes round one's question and digest again, with --plan FILE" if a.plan else
            "; see colony consult -h"))
    read = lambda f: sys.stdin.read() if f == "-" else Path(f).expanduser().read_text()
    try:
        rec = consult.run(root, a.decision, a.question, read(a.digest), read(a.plan) if a.plan else None,
                          2 if a.plan else 1)
    except (ValueError, OSError) as err:
        print(err, file=sys.stderr)
        return 2
    print(consult.report(rec))
    return 0


def cmd_room(a):
    """One pass in the research room on a generic prompt from stdin: it can only search and read the web. Prints the
    screened envelope (the pass's own text with --no-screen); exit 0 done, 5 held by the screen, 3 hung, 2 error.
    Its run folder, for audit, on stderr."""
    from . import room
    prompt = sys.stdin.read()
    if not prompt.strip():
        raise SystemExit("colony room < prompt (the prompt on stdin); see colony room -h")
    try:
        from . import tokens
        with tokens.for_project(board.root_of()):
            out = room.research(prompt, family=a.provider, model=a.model, effort=a.effort, timeout=a.timeout,
                                screen=not a.no_screen)
    except (ValueError, OSError) as err:
        print(f"colony room: {err}", file=sys.stderr)
        return 2
    print(f"colony room: {out['status']}, sandbox {out['sandbox']}, {len(out['tools'])} tool calls; {out['run_dir']}"
          + (f" ({out['error']})" if out["error"] else ""), file=sys.stderr)
    if out["status"] == "done":
        print(out["envelope"] if not a.no_screen else out["text"])
    return {"done": 0, "held": 5, "hung": 3}.get(out["status"], 2)


def _piped(wait=2.0):
    """What was piped in. Claude Code writes its status line's JSON and closes; an agent running the command by hand
    for its usage line gives it an input that stays open and silent, and a plain read waited there until the agent's
    tool gave up (a project, Nov 24). So it reads only what arrives within a moment."""
    import select
    try:
        if sys.stdin.isatty():
            return ""
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return ""
    chunks, end = [], time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        if not select.select([fd], [], [], left)[0]:
            break
        data = os.read(fd, 65536)
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks).decode("utf-8", "replace")


def cmd_statusline(a):
    """(Claude Code's status line) Record the usage limits Claude Code hands its status line, then show the
    person's own status line if they set one, else a short line of their own usage."""
    from . import usage
    raw = _piped()
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        payload = {}
    try:
        usage.record_claude(payload)
        from . import board, context
        context.usage(board.root_of(), payload)
    except OSError:
        pass
    from .providers import get
    try:
        own = (json.loads((get("claude").config_home() / "settings.json").read_text()).get("statusLine") or {}).get("command")
    except (OSError, ValueError, AttributeError):
        own = None
    if own and "colony statusline" not in own:
        r = subprocess.run(own, shell=True, input=raw, capture_output=True, text=True, timeout=10)
        print(r.stdout.rstrip("\n"))
        return 0
    model = (payload.get("model") or {}).get("display_name") or ""
    print(" · ".join(filter(None, [model, usage.line("claude")])))
    return 0


def cmd_pin(a):
    """Pin something for the person: a file in the project or a URL, shown at the top of its page."""
    from . import board, pins
    root = board.root_of()
    try:
        pin = pins.add(root, a.target, a.title or "", a.why or "", by="agent", group=a.group or "", announce=True)
        if a.top:
            pins.top(root, pin["id"], True, by="agent")
    except FileNotFoundError:
        print(f"no file {a.target} in this project", file=sys.stderr)
        return 2
    print(f"pinned {pin['id']}: {pin['title']}" + (f" under \"{pin['group']}\"" if pin.get("group") else ""))
    # the headings in use, so the next pin can go under one of them (before this, an agent had to read pins.jsonl)
    print("Headings in use: " + _headings(pins.pins(root)))
    return 0


def _headings(kept):
    """The Library's headings in use, each with how many it holds; those under none, counted last."""
    counts = {}
    for p in kept:
        counts[p.get("group") or ""] = counts.get(p.get("group") or "", 0) + 1
    named = [f"\"{g}\" ({n})" for g, n in counts.items() if g]
    return ", ".join(named + ([f"under none ({counts['']})"] if "" in counts else [])) or "none yet"


def cmd_show(a):
    """Put a deliverable in the project's showcase for the person to see and comment on, if they like."""
    from . import board, showcase
    root = board.root_of()
    dead = _dead_link(a.link or "")
    if dead:
        print(f"colony: {a.link} doesn't open ({dead}); the person would tap a dead link. Start it, or show it once it runs.",
              file=sys.stderr)
        return 2
    try:
        x = showcase.add(root, a.title, a.what, a.try_ or "", a.link or "", a.item)
    except FileNotFoundError:
        print(f"no file {a.link} in this project", file=sys.stderr)
        return 2
    except ValueError as err:
        print(f"colony: {err}", file=sys.stderr)
        return 2
    before = showcase.earlier(root, x)
    board.showcase_notice(root, x, version=bool(before))
    print(f"shown {x['id']}: {x['title']} (the person may comment; it arrives as a note)")
    if before:                       # a new version of a deliverable: one card, the earlier showings kept under it
        print(f"It becomes the card for {x['link']}, its earlier showings ({len(before)}) folded under it, each kept with its "
              "date, story and comments.")
    return 0


def _dead_link(link, timeout=8):
    """Why a web link doesn't open, or "" if it does (or isn't a web link)."""
    import urllib.error
    import urllib.request
    if not link.startswith(("http://", "https://")):
        return ""
    try:
        with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": "colony-check"}), timeout=timeout):
            return ""
    except urllib.error.HTTPError as err:
        return "" if err.code in (401, 403) else f"it answers {err.code}"     # behind a login is still there
    except (urllib.error.URLError, OSError, ValueError) as err:
        return str(getattr(err, "reason", err))[:120]


def _uncommitted(root):
    """Tracked files with changes not committed, in the project's git (none if it isn't one). An instructions file
    whose only change is colony's own section, rewritten whenever colony's guidance changes, is colony's change and
    not the item's: every `colony ready` once warned of it (a project, Nov 25)."""
    from .providers import without_colony
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(root), capture_output=True, text=True)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=str(root), capture_output=True, text=True)
    if r.returncode or top.returncode:
        return []
    top = Path(top.stdout.strip())

    def colonys(name):                      # porcelain paths are from the repository's top
        if Path(name).name not in ("CLAUDE.md", "AGENTS.md"):
            return False
        head = subprocess.run(["git", "show", f"HEAD:{name}"], cwd=str(top), capture_output=True, text=True)
        try:
            return not head.returncode and without_colony((top / name).read_text()) == without_colony(head.stdout)
        except OSError:
            return False
    return [n for n in (l[3:] for l in r.stdout.splitlines() if l.strip()) if not colonys(n)]


def _commit_mark(root, item, was):
    """The [?] `colony ready` just set, committed on its own where it is the plan's only change since its last commit:
    left loose, it came back to the agent as uncommitted work in the same command's check (a project, Nov 25). Any
    other change to the plan stays the agent's to commit."""
    from . import board, lead
    path = lead.plan_path(root)
    head = subprocess.run(["git", "show", "HEAD:./ROADMAP.md"], cwd=str(path.parent), capture_output=True, text=True)
    if head.returncode or not path.exists():
        return False                        # not in git (a private project's plan), or not committed yet
    marked, before = board.with_mark(head.stdout, item, "?")
    if before != was or marked == head.stdout or path.read_text() != marked:
        return False
    done = subprocess.run(["git", "commit", "--only", "--no-verify", "-q", "-m", f"{item}: ready for the person's OK",
                           "--trailer", "Colony-Agent: " + Path(root).resolve().name, "--", "ROADMAP.md"],
                          cwd=str(path.parent), capture_output=True, text=True)
    return not done.returncode


def cmd_hint(a):
    """The plan's shape hints: the open ones, or settle one with your reasoning (quiet until the vision changes)."""
    from . import board, hints
    root = board.root_of()
    if a.action == "keep":
        if not a.key or not a.why:
            print('usage: colony hint keep KEY "why its shape stays"', file=sys.stderr)
            return 2
        from . import lead
        try:
            lead.require_lead(root, root)      # settling a hint is a judgement on the plan: the lead's
        except ValueError as err:
            print(err, file=sys.stderr)
            return 1
        hints.keep(root, a.key, a.why)
        print(f"settled {a.key}: not raised again until the vision changes")
        return 0
    for key, _, text in hints.open_hints(root):
        print(f"{key}: {text}")
    return 0


def cmd_regroup(a):
    """Organize the Library: one entry under a heading, or every entry under one heading renamed to another."""
    from . import board, pins
    root = board.root_of()
    if a.rename:
        moved = [p for p in pins.pins(root) if (p.get("group") or "") == a.target]
        for p in moved:
            pins.regroup(root, p["id"], a.heading)
        print(f"renamed '{a.target}' to '{a.heading}' ({len(moved)} entries)")
        return 0
    if not pins.get(root, a.target):
        print(f"no Library entry {a.target}", file=sys.stderr)
        return 2
    pins.regroup(root, a.target, a.heading)
    print(f"{a.target} is now under '{a.heading}'")
    return 0


def cmd_unpin(a):
    from . import board, pins
    root = board.root_of()
    if not pins.get(root, a.id):
        print(f"no pin {a.id}", file=sys.stderr)
        return 2
    pins.archive(root, a.id, a.why or "", by="agent")
    print(f"archived {a.id}: folded away in the Library's archive, out of your context")
    return 0


def cmd_bench(a):
    """The benchmark cards: a summary of the lineup, one model's card, or records researched for a new model."""
    from . import bench
    if a.what == "import":
        rows = [json.loads(l) for l in Path(a.arg).read_text().splitlines() if l.strip()]
        added, bad = bench.add(rows)
        if added:
            from . import selection
            selection.reconcile()
        print(f"{added} new record(s) kept; {len(rows) - added - len(bad)} already kept")
        for line, wrong in bad:
            print(f"line {line} skipped: {'; '.join(wrong)}", file=sys.stderr)
        return 1 if bad else 0
    if a.what == "key":                     # from stdin, so it never sits in shell history
        bench.set_key(sys.stdin.read())
        print("Artificial Analysis key " + ("saved" if bench.aa_key() else "removed"))
        return 0
    if a.what == "fetch":
        out = bench.refresh()
        from . import selection
        selection.reconcile()
        if out["error"]:
            print(f"colony: {out['error']}", file=sys.stderr)
            return 1
        print(f"{out['models']} models from Artificial Analysis (Intelligence Index {out['version'] or 'unversioned'}); "
              f"{out['added']} record(s) for the lineup; matched: "
              f"{', '.join(out['matched']) or 'none'}" + (f"; not in their data: {', '.join(out['missing'])}" if out["missing"] else ""))
        return 0
    if a.what == "discover":
        from . import providers
        looked = providers.discover(force=True)
        for k in looked:
            ms = providers.available(providers.get(k))
            print(f"{providers.get(k).label}: {', '.join(m for m, _ in ms) or 'none confirmed'}")
        return 0
    if a.what == "pending":
        print("\n".join(bench.pending()) or "no card waits for independent scores")
        return 0
    if a.what == "card":
        c = bench.card(a.arg)
        print(f"{c['name']} ({c['model']})" + ("  PENDING: no independent overall score yet" if c["pending"] else ""))
        for e in c["entries"]:
            doms = ", ".join(f"{d} {s}" for d, s in e["domains"].items() if d != "overall")
            head = f"overall {e['overall']} ({', '.join(e['headline'])})" if e["overall"] is not None else "overall: no data"
            cost = f"; {e['cost']['benchmark']}: {e['cost']['value']} {e['cost']['unit']}" if e["cost"] else "; cost: no data"
            print(f"  {e['effort'] or '(effort not stated)':10} {head}; {doms or 'no domain scores'}{cost}")
            for r in e["raw"]:
                print(f"      {r['source']} {r['benchmark']} {r['version'] or ''}: {r['value']} {r['unit']} "
                      f"({r['kind']}, {r['date']})")
        if c["untested"]:
            print(f"  no independent data at: {', '.join(c['untested'])}")
        for n in c["notes"]:
            print(f"  - {n}")
        return 0
    for e in bench.standings():
        print(f"{bench.entry_name(e):32} overall {e['overall'] if e['overall'] is not None else '—':>3}  "
              + ", ".join(f"{d} {s}" for d, s in e["domains"].items() if d != "overall"))
    if bench.pending():
        print("pending (no independent overall score yet): " + ", ".join(bench.pending()))
    return 0


def cmd_models(a):
    """This project's helper tiers: colony's default from the cards, or the project's own choice for a tier."""
    from . import bench, board, providers, selection
    root = board.root_of()
    provider = providers.of(root)
    family = providers.key(provider)
    if a.what in ("set", "reset"):
        tier, model, effort = (a.args + [None, None, None])[:3]
        if tier not in bench.TIERS or (a.what == "set" and not model):
            raise SystemExit(f"colony models set TIER MODEL [EFFORT], or colony models reset TIER; tiers: {', '.join(bench.TIERS)}")
        if a.what == "set" and not selection.concrete(family, dict(model=model, effort=effort)):
            pair = model + (f" at {effort} effort" if effort else "")
            print(f"The {tier} tier here runs on {provider.label}. {pair} is unavailable there.", file=sys.stderr)
            return 2
        bench.set_plan(root, tier, model if a.what == "set" else None, effort, a.why or "")
        try:
            bench.write_helpers(root)
        except selection.Unavailable as err:
            print(f"Choice saved. {err} — run colony models to see which tiers need attention.", file=sys.stderr)
            return 2
        print(f"{root.name}: {tier} → " + (f"{model}" + (f" at {effort}" if effort else "") if a.what == "set" else "colony's default"))
        return 0
    status = 0
    for tier in bench.TIERS:
        try:
            r = selection.helper(root, tier)
        except selection.Unavailable as err:
            print(f"{tier:8} {err}", file=sys.stderr)
            status = 2
            continue
        print(f"{tier:8} {r['model']} {r['effort'] or ''}".rstrip() + ("   (this project's choice)" if r["own"] else f"   {r['why']}"))
    waiting = bench.unmeasured(family)
    if waiting:
        print("not yet measured (not picked until they are): " + ", ".join(waiting))
    return status


def cmd_research(a):
    """The colony's research library: look before researching; add what others may reuse."""
    from . import board, research
    if a.add:
        try:
            r = research.add(a.add, a.title or "", a.question or "", board.root_of(), a.recheck, a.tag)
        except (ValueError, OSError) as err:
            print(err, file=sys.stderr)
            return 2
        print(f"{'Revised' if r.get('history') else 'Kept for every project as'} {r['id']}; look again by {r['recheck']}.")
        return 0
    if a.show:
        try:
            print(research.show(a.show))
        except KeyError:
            print(f"no entry {a.show}", file=sys.stderr)
            return 2
        return 0
    found = research.look(" ".join(a.words)) if a.words else research.entries()[:20]
    for r in found:
        print(research.line(r))
    if not found:
        print("Nothing in the library on that." if a.words else "The library is empty.")
    else:
        print("Read one: colony research --show ID")
    return 0


def cmd_lesson(a):
    """Lessons: adopt one from evidence (an agent's own), retire one the evidence turned against, or list them."""
    from . import board, lessons
    from .project_names import name_of
    try:
        if a.propose:
            action, text = a.propose
            project = None
            if a.project:
                project = next((p for p in board.projects() if p.name == a.project), None)
                if project is None:
                    raise ValueError(f"no project {a.project}")
            r = lessons.adopt(action, text, a.evidence or "", board.root_of(), project)
            same = [x for x in lessons.standing(action, project) if x["id"] != r["id"]]
            print(f"Adopted {r['id']} for colony {action} ({'every project' if r['scope'] == 'colony' else name_of(r['scope'])}): "
                  "it shows each time an agent takes that action; the person can retire it.")
            if same:
                print("Already standing for that action; if yours repeats or contradicts one, retire the one that should go "
                      "(colony lesson --retire ID --why \"...\"):\n" + "".join(f"- {x['id']}: {x['text']}\n" for x in same), end="")
            if len(same) >= lessons.MOST:
                print(f"Only {lessons.MOST} are shown for an action: merge or retire one.")
            return 0
        if a.recurred:
            adopted = sum(1 for r in lessons.load() if r.get("decided") and r["state"] != "declined")
            print(f"Of {adopted} adopted, the mistake came back despite (the measure is the first number below):")
            print(sum(1 for r in lessons.load() if r.get("suspected")))
            return 0
        if a.retire:
            lessons.retire(a.retire, a.why or "")
            print(f"{a.retire} retired.")
            return 0
    except (ValueError, StopIteration) as err:
        print(err or "no such lesson", file=sys.stderr)
        return 2
    for r in lessons.load():
        if r["state"] in ("adopted", "proposed", "suspect"):
            where = "every project" if r["scope"] == "colony" else name_of(r["scope"])
            print(f"{r['id']} [{r['state']}] {lessons.action_label(r)} · {where} · shown {r.get('shown', 0)}: {r['text']}")
    return 0


def cmd_rule(a):
    """The person's standing rules for this project: record one they gave, retire one they lifted, or list them."""
    from . import board, rules
    root = board.root_of()
    try:
        if a.retire:
            rules.retire(root, a.retire, a.text or "")
            print(f"{a.retire} retired.")
            return 0
        if a.text:
            r = rules.add(root, a.text, a.words or "", why=a.why or "", context=a.context or "", given=a.given)
            print(f"Kept as {r['id']}: it comes back to you at every session start, after a compaction too.")
            return 0
    except (ValueError, KeyError) as err:
        print(err if isinstance(err, ValueError) else f"no rule {a.retire}", file=sys.stderr)
        return 2
    for r in rules.rules(root):
        print(f"{r['id']}  {r['text']}  (their words: {r['words']})" + (f"  why: {r['why']}" if r.get("why") else ""))
    if not rules.rules(root):
        print("No standing rules here.")
    return 0


def cmd_wake(a):
    """A timed wake: a note to this project (or NAME) when it comes due, in place of a sleeping process or a cron
    job; or the ones waiting (--list), or one cancelled (--cancel ID)."""
    from . import board, wakes
    words = list(a.words)
    if len(words) > 2:
        raise SystemExit('colony wake: one project name at most, then why in quotes: colony wake --in 2h "why"')
    making = not (a.list or a.cancel)
    name = words.pop(0) if len(words) == 2 or (words and not making) else None
    why = words[0] if words else ""
    caller = board.root_of()
    root = _project(name) if name else caller
    by = "agent" if Path(root).resolve() == Path(caller).resolve() else Path(caller).name
    try:
        if a.cancel:
            wakes.cancel(root, a.cancel, by=by)
            print(f"{a.cancel} cancelled.")
            return 0
        if making:
            w = wakes.make(root, why, at=a.at, within=a.within, every=a.every, by=by)
            print(f"Kept as {w['id']}: due {wakes.when(w)}" + (f", then every {a.every}" if a.every else "")
                  + (", with this project's other weekly work" if w.get("every", 1) % wakes.WEEK == 0 and not w.get("own") else "")
                  + ". It arrives as a note once the console is idle; nothing runs "
                    "meanwhile. `colony wake --cancel ID` if it is no longer needed.")
            return 0
    except (ValueError, KeyError) as err:
        print(err if isinstance(err, ValueError) else f"no waiting wake {a.cancel}", file=sys.stderr)
        return 2
    found = wakes.waiting(root)
    for w in found:
        print(f"{w['id']}  {wakes.when(w)}" + (f"  every {wakes.span(w['every'])}" if w.get("every") else "") + f"  {w['why']}")
    if not found:
        print("No wakes waiting.")
    return 0


PINS_WHOLE = 12          # entries a Library may hold and still be listed whole (R379)


def cmd_pins(a):
    """What the Library holds, under its headings as the board shows them; those under none last. A long one gives its
    headings first, and one heading's entries when it is named."""
    from . import board, pins
    root = board.root_of()
    for ident, on in ((a.top, True), (a.untop, False)):
        if ident:
            if not pins.get(root, ident):
                print(f"no Library entry {ident}", file=sys.stderr)
                return 2
            pins.top(root, ident, on, by="agent")
            print(f"{ident} is {'kept at' if on else 'no longer at'} the top")
            return 0
    kept = pins.pins(root)
    heads = list(dict.fromkeys(p.get("group") or "" for p in sorted(kept, key=lambda p: p["at"])))
    if a.heading:
        heads = [h for h in heads if h.lower() == a.heading.strip().lower()]
        if not heads:
            print(f"no heading \"{a.heading}\" in the Library. In use: {_headings(kept)}", file=sys.stderr)
            return 2
    elif len(kept) > PINS_WHOLE and any(heads) and not a.all:
        first = [p for p in kept if p.get("top")]
        print("".join(f"At the top: {p['id']}  {p['title']}  ({p['target']})\n" for p in first)
              + f"{len(kept)} entries: {_headings(kept)}\nOne heading's: colony pins HEADING. Everything: colony pins --all")
        return 0
    kept.sort(key=lambda p: not p.get("top"))
    for g in [h for h in heads if h] + [""] * ("" in heads):
        print(f"{g or 'Under no heading'}:")
        for p in (p for p in kept if (p.get("group") or "") == g):
            print(f"  {p['id']}  {p['kind']:6} {p['by']:6} {p['title']}  ({p['target']}){'  [top]' if p.get('top') else ''}")
    return 0


def _clip_read(i):
    """One item whole, as the agent reads it."""
    from . import board, clipboard
    out = [f"{i['id']} {i['title']}", i.get("line"), i.get("direction") and f"Their direction: {i['direction']}"]
    out.append("; ".join((["an idea"] if i.get("later") else []) + clipboard.marks(i)))
    out.append(i.get("link") and f"file: {i['link']}" + (f" (\"{i['open']}\")" if i.get("open") else "")
               + (", a draft they may change" if i.get("draft") else ""))
    out.append(i.get("where") and f"where: {i['where']}")
    out.append(i.get("asked") and f"asked: {i['asked']}")
    if c := i.get("closed"):
        out.append(f"in the Archive since {board.on_day(c['at'])}, by the {c['by']}" + (f": {c['why']}" if c.get("why") else ""))
    out += [f"- {c['by']}, {c.get('day') or board.on_day(c.get('at'))}: {c['text']}" for c in i.get("comments") or []]
    return "\n".join(x for x in out if x)


def _clip_ask(root, a):
    """A question on an item: `colony gate`, its card opening the item."""
    from . import clipboard
    i = clipboard.item(root, a.id)
    if i and i.get("asked"):
        raise ValueError(f"{a.id} is already asked about ({i['asked']}): colony clip unask {a.id} \"why\" first.")
    if i and i.get("hidden"):                        # the person is about to be asked about it, so it is in their sight
        clipboard.change(root, a.id, hidden=False)
    given = dict.fromkeys(("item", "when", "told", "default", "because", "reframes", "consult", "points", "by", "rise",
                           "not_before", "withdraw", "answered", "context"))
    return cmd_gate(argparse.Namespace(**given, question=a.question, why=a.why or (i or {}).get("line", ""), option=a.option,
                                       recommended=a.recommended, open=f"clip:{a.id}", accept=[], reject=[], weighed=[]))


def cmd_clip(a):
    """The project's Clipboard, from its agent's side (colony/clipboard.py). Nothing here is told back as a note."""
    from . import board, clipboard
    root, do = board.root_of(), a.do or "show"
    if getattr(a, "id", None):
        a.id = a.id.upper()
    try:
        if do == "show":
            d = clipboard.load(root)
            g = clipboard.groups(d)
            here = [i for i in g["ask"] + g["help"] + g["open"] + g["hidden"] if i.get("asked") or not i.get("later")]
            ideas = [i for i in d["items"] if i not in here]
            if getattr(a, "ideas", False):
                print("\n".join(map(clipboard.listed, ideas)) or "No ideas on it.")
                return 0
            for i in here:
                print(clipboard.listed(i) + (f"\n  Their direction: {i['direction']}" if i.get("direction") else ""))
            if not here:
                print("Nothing open on it.")
            if ideas:
                print(f"Ideas: {len(ideas)} (colony clip show --ideas)")
            if d.get("note"):
                print(f"Your sentence at the top: {d['note']}")
        elif do == "read":
            i = clipboard.item(root, a.id) or next((x for x in clipboard.closed(root) if x["id"] == a.id), None)
            if not i:
                raise ValueError(f"{a.id} isn't on the clipboard.")
            print(_clip_read(i))
        elif do in ("add", "set"):
            given = {k: v for k, v in (("title", a.title), ("line", a.line), ("direction", a.direction), ("help", a.help_wanted),
                                       ("link", a.file), ("open", a.open), ("where", a.where)) if v is not None}
            if a.idea or a.now:
                given["later"] = a.idea
            if a.draft or a.no_draft:
                given["draft"] = a.draft
            if a.mine:
                given["help"] = False
            if do == "add":
                print(clipboard.add(root, given.pop("title"), given.pop("line", ""), by="agent", **given)["id"])
            elif not given:
                raise ValueError("Say what to change: colony clip set -h")
            else:
                print(clipboard.listed(clipboard.change(root, a.id, **given)))
        elif do == "say":
            clipboard.say(root, a.id, a.text)
        elif do == "ask":
            return _clip_ask(root, a)
        elif do == "unask":
            clipboard.unask(root, a.id, a.why)
        elif do == "off":
            clipboard.off(root, a.id, a.outcome or "")
            print(f"{a.id} is in the Archive" + ("" if a.outcome else ", without an outcome (--outcome says what came of it)"))
        elif do == "back":
            print(clipboard.listed(clipboard.back(root, a.id)))
        elif do == "note":
            clipboard.note(root, a.text)
        elif do == "takeover":
            d, lost = clipboard.takeover(root, a.page)
            print(f"The Clipboard has its {len(d['items'])} items; {d['from']} stays where it is, its pin in the archive, and its "
                  "addresses open the Clipboard. A compaction carries the list by itself now: if your open topics hold a copy "
                  'of it, record them again without it (colony topic-closed --open "...").')
            if lost:
                print("Named there and no longer in the project, so left out: " + "; ".join(lost))
    except (ValueError, OSError) as err:
        print(str(err), file=sys.stderr)
        return 2
    return 0


def _clip_parser(sub):
    p = sub.add_parser("clip", help="the Clipboard: what is in play here, shared with the person",
                       description="The Clipboard is the short list of what is in play between the person and you: both see "
                       "it, both write to it, and after a compaction you get it back. An item says what and where in a line "
                       "or two; its outcome goes in the project's own files first, then the item comes off. --direction "
                       "holds what the person asked for on the item, in few words.")
    p.set_defaults(fn=cmd_clip)
    do = p.add_subparsers(dest="do", metavar="COMMAND")
    x = do.add_parser("show", help="what is open, what needs the person marked"); x.add_argument("--ideas", action="store_true", help="the ideas for later instead")
    x = do.add_parser("read", help="one item whole, with its comments; one in the Archive too"); x.add_argument("id")
    for name, said in (("add", "put something on it"), ("set", "change an item")):
        x = do.add_parser(name, help=said)
        if name == "add":
            x.add_argument("title"); x.add_argument("line", nargs="?", help="one or two plain sentences")
        else:
            x.add_argument("id"); x.add_argument("--title"); x.add_argument("--line")
        x.add_argument("--direction", metavar="TEXT", help="what the person asked for on it, in few words")
        when, who, draft = (x.add_mutually_exclusive_group() for _ in range(3))
        when.add_argument("--idea", action="store_true", help="for later: counted, not listed, after a compaction")
        who.add_argument("--help-wanted", nargs="?", const=True, metavar="WHAT", help="the person could help, and with what")
        x.add_argument("--file", metavar="PATH", help="a file they can open from it, from the project's folder")
        x.add_argument("--open", metavar="WORDS", help="what the link to --file says")
        draft.add_argument("--draft", action="store_true", help="they may change --file (markdown) where they read it")
        x.add_argument("--where", metavar="PATH", help="where you find its facts, shown to you alone")
        if name == "set":
            when.add_argument("--now", action="store_true", help="in play, no longer an idea")
            who.add_argument("--mine", action="store_true", help="no help of theirs needed")
            draft.add_argument("--no-draft", action="store_true", help="no longer a draft they may change")
        else:
            x.set_defaults(now=False, mine=False, no_draft=False)
    x = do.add_parser("say", help="answer under an item"); x.add_argument("id"); x.add_argument("text")
    x = do.add_parser("ask", help="an item truly needs them: the question goes to their Inbox and opens it")
    x.add_argument("id"); x.add_argument("question", help="one sentence ending in '?'")
    x.add_argument("--why", default="", help="what brought it up and what depends on it (default: the item's line)")
    x.add_argument("--option", action="append", default=[], help="an answer they can tap (repeat for each)")
    x.add_argument("--recommended", help="the option you recommend")
    x = do.add_parser("unask", help="take the question back"); x.add_argument("id"); x.add_argument("why")
    x = do.add_parser("off", help="done with: into the Archive"); x.add_argument("id")
    x.add_argument("--outcome", metavar="TEXT", help="what came of it, once it is in the project's files")
    x = do.add_parser("back", help="out of the Archive again"); x.add_argument("id")
    x = do.add_parser("note", help='one sentence of yours at the top ("" for none)'); x.add_argument("text")
    x = do.add_parser("takeover", help="once: take over the list of an old clipboard page"); x.add_argument("page")


def _hook_input():
    """What a hook was handed on stdin, if anything: never waits on a terminal or an open pipe."""
    import select
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        ready, _, _ = select.select([sys.stdin], [], [], 0.2)
        return json.loads(sys.stdin.read() or "{}") if ready else {}
    except (ValueError, OSError):
        return {}


def _take(root, key, payload):
    """A take of the project's files as this turn starts, for the replay bench (R300): replay.py take, detached and
    niced, never waited on, printing nothing here. COLONY_MOMENTS names where takes are kept, or off."""
    try:
        from . import board
        store = os.environ.get("COLONY_MOMENTS") or str(board.machine_state() / "moments")
        if store == "off":
            return
        event = str(payload.get("hook_event_name") or "") + (f":{payload['source']}" if payload.get("source") else "")
        subprocess.Popen([sys.executable, "-I", str(Path(__file__).with_name("replay.py")), "take",
                          str(board.workdir(root)), "--store", store, "--root", str(root), "--at", repr(time.time()),
                          "--event", event, "--session", str(payload.get("session_id") or ""),
                          "--transcript", str(payload.get("transcript_path") or ""), "--provider", str(key)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True, cwd="/")
    except Exception:
        pass                            # never a reason the turn loses its notes and mail


def _console_hook_allowed(root, provider, payload=None):
    """Optional hook scope: a project's board console running the expected provider, never cwd alone."""
    from . import context, providers
    if (provider or (payload or {}).get('session_id')) and not context.in_project(root, payload):
        return False
    return (not provider or (os.environ.get("COLONY_CONSOLE") == context.seat(root)
                            and providers.PROVIDERS.get(provider) is context.program(root)))


HOOK_SCOPE_MESSAGE = ("Colony hook skipped outside the matching project's board console. Use that console for "
                      "automatic delivery. For manual delivery, explicitly choose the intended project with "
                      "COLONY_PROJECT=/absolute/project/path colony notes --deliver; do not infer it from a shared folder.")


def cmd_context(a):
    """Context status, or provider compaction hooks scoped to this exact console."""
    from . import board, context
    payload = _hook_input() if a.hook else {}
    if a.hook == 'before' and payload.get('agent_id') and a.console != 'codex':
        # PROVIDER: Claude Code asks a helper's compaction of the same hook, naming the helper (R205)
        from . import compaction
        code, out, err = compaction.moment_hook(payload)
        if out:
            print(out, flush=True)
        if err:
            print(err, file=sys.stderr, flush=True)
        return code
    root = board.root_of()
    if not a.hook:
        print(json.dumps(context.read(context.file(root)), indent=2))
        return 0
    try:
        if a.hook == 'before':
            context.before_compact(root, a.console, payload)
        else:
            text = context.on_prompt(root, a.console, payload)
            if text:
                output = json.dumps({'hookSpecificOutput': {'hookEventName': payload['hook_event_name'],
                                    'additionalContext': text}}) if a.console == 'codex' else text
                print(output, flush=True)
                context.delivered(root, payload)
            return 0
    except (OSError, ValueError, RuntimeError) as err:
        print(f"Colony context restoration pending: {err}", file=sys.stderr)
    if a.console == 'codex':
        print('{}')
    return 0


def cmd_turn(a):
    """The provider's end-of-turn hook: if the turn asked the person something, it waits on them."""
    from . import board, providers
    root = board.root_of()
    if not _console_hook_allowed(root, a.console):
        print(HOOK_SCOPE_MESSAGE, file=sys.stderr)
        return 0
    if not (root / ".board").exists():
        return 0
    payload = _hook_input()
    if not _console_hook_allowed(root, a.console, payload):
        return 0
    if a.console == 'codex':
        from . import codex_remote
        if not codex_remote.accepts_hook(root, payload):
            return 0
    from . import context, waiting
    (root / ".board" / waiting.WAITING).unlink(missing_ok=True)     # a turn's end ends its wait on mail (R237)
    payload.setdefault("hook_event_name", "Stop")
    ended = time.time()
    provider = context.program(root)
    try:
        if context.scoped(root, a.console or providers.key(provider), payload):
            from . import throttle
            throttle.record_turn(root, provider.finished_turn_start(payload), ended)
    except OSError:
        pass                    # a transcript not kept here must still be able to finish
    opened = board.take_turn_gates(root)            # the gates this turn opened: its question in Chat is theirs
    if context.carry_reply(root, a.console or providers.key(context.program(root)), payload):
        return 0
    key, text = context.program(root).turn_text(payload)      # PROVIDER: its last words as handed over, else its transcript
    # the turn asks the person when its agent said so (colony needs-you). A turn whose words can't be read keeps the
    # agent's word for the next one that can be, never spends it on nothing.
    if not text.strip():
        board.hold_needs_you(root)
    elif (asked := board.take_needs_you(root)) is not None:
        board.record_ask(root, key, text, explicit=True, gates=opened, question=asked)
    board.said_reply(root, text)                    # the agent's answer to the person's own words, if they spoke
    from . import continuation
    continuation.after_turn(root)
    return 0


def _week_limit_line(root):
    """The week limit an agent hears of each turn (usage.limits_line); a fault reading it never costs the turn its notes."""
    from . import usage
    try:
        return usage.limits_line(root)
    except Exception:
        return ""


def cmd_notes(a):
    from . import board
    root = board.root_of()
    if not _console_hook_allowed(root, a.console):
        print(HOOK_SCOPE_MESSAGE)
        return 0
    if not (root / ".board").exists():
        return 0                                  # not on the board: the hooks stay silent
    if a.deliver:
        # Printed for the provider to put in the agent's context: Claude Code's hooks do (providers.py wire()).
        from . import mail, console, providers
        payload = _hook_input()
        if not _console_hook_allowed(root, a.console, payload):
            return 0
        if a.console == 'codex':
            from . import codex_remote
            if not codex_remote.accepts_hook(root, payload):
                return 0
        from . import vision, context, lead, nest, rules, continuation, lessons
        payload.setdefault("hook_event_name", "SessionStart" if a.session else "UserPromptSubmit")
        registered = context.register(root, a.console or providers.key(context.program(root)), payload)
        if registered:                  # the project's own agent's turn: its files kept as they stand (R300)
            _take(root, a.console or providers.key(context.program(root)), payload)
        if a.session:                   # a start, a /clear, a compaction: a new context window; a resume carries it on
            try:
                lessons.new_window(root, resumed=payload.get('source') == 'resume')
            except Exception:
                pass                    # never a reason the turn loses its notes and mail
        if a.session and payload.get('source') != 'compact':
            providers.discover(calls=False, only=a.console or providers.key(context.program(root)))
        vision.observe(root)
        seen = os.environ.get("COLONY_CONSOLE") == context.seat(root) and context.program(root).conversation(payload)
        if seen:                                                                      # the board's console, no other here
            console.remember(root, *seen)
        prompt = str(payload.get("prompt") or "")
        if payload.get('hook_event_name') == 'UserPromptSubmit' and prompt and \
                context.scoped(root, a.console or providers.key(context.program(root)), payload):
            console.confirm_input(context.seat(root), prompt)
        resumed = (_persons(prompt) and payload.get('hook_event_name') == 'UserPromptSubmit' and bool(board.paused(root))
                   and board.resume_project(root, by_message=True) == "resumed")   # before its notes and mail are read
        if _persons(prompt):
            board.answer_asks(root, "in the console")        # the person answered there themselves
            board.drop_held_needs_you(root)
            board.said(root, _unpasted(prompt))              # their own words, kept with the agent's answer to them
        from . import bench
        standing = bench.plan_text(root) if a.session else ""   # the helper tiers, every session
        fresh, still = board.deliver(root, session=a.session, mark=False)
        held_back = context.holds_delivery(root, prompt)        # R189: a move's carry-over request takes nothing with it
        if held_back:
            fresh = []
        fresh, own = vision.delivery(root, fresh)
        still, earlier_own = vision.delivery(root, still)
        # what the person left for the next turn (R214), handed in with this one's prompt as a new note is: never at a
        # session's start or with a move's carry-over; one a Strongest, now paste carries is in the prompt already
        from . import parked
        pending = [] if a.session or held_back else parked.waiting(root)
        # A person can resend their waiting draft with another paragraph. The prompt
        # itself delivers it. A mere substring or a card answer still needs its context.
        direct = _unpasted(prompt).strip() if pending and _persons(prompt) else ""
        included = [m["id"] for m in pending if not m.get("re") and
                    (direct == m["text"] or direct.startswith(m["text"] + "\n\n"))]
        left = [m for m in pending if m["id"] not in included and parked.prefix(m) not in prompt]
        if any(not m.get("re") for m in left):                  # replies on cards already answered their own question
            board.answer_asks(root, "by a message left for this turn")   # their words, as a note of theirs answers
            board.drop_held_needs_you(root)
        if any(board.answers_ask(n) for n in fresh):
            board.answer_asks(root, "by a note")                 # the person wrote back
            board.drop_held_needs_you(root)
        new_mail, open_asks = mail.deliver(root, session=a.session, mark=False)
        if held_back:
            new_mail = []
        try:
            engagement, engagement_receipt = lead.engage(root, mark=False, with_receipt=True)
        except Exception as error:                      # a sync problem never costs the turn its notes and mail
            engagement, engagement_receipt = f"Colony could not sync this workspace: {error}", None
        spoke = _persons(prompt) or bool(left) or any(n.get("author") not in board.NOT_PERSON
                                                      for n in fresh)          # the person, in the console or on the board
        try:                                            # R185: never a reason the turn loses its notes and mail
            nest_line, nest_receipt = nest.answers_line(root, session=a.session)
        except Exception:
            nest_line, nest_receipt = "", None
        # SessionStart restores the native goal's objective. In a delayed restore the context hook instead
        # emits its carry-over on the first prompt. In both cases the seat also needs the actual goal state.
        goal_line = ''
        if registered and a.console == 'codex':
            job = context.read(context.file(root)).get('job') or {}
            if a.session or (job.get('phase') == 'emitted' and job.get('session') == payload['session_id']):
                mid_turn = (a.session and payload.get('source') == 'compact' and job.get('mid_turn')
                            and job.get('session') == payload['session_id'] and not job.get('move_to')
                            and job.get('phase') in ('prepared', 'emitted'))
                goal_line = continuation.session_line(root, payload['session_id'], mid_turn=mid_turn)
        rules_text = rules.session_text(root) if a.session else ''
        nest_text = nest.session_text(root) if a.session else ''
        role_text = lead.role_text(root) if a.session else ''
        if a.session:                   # a resume's conversation still holds the session text, unless it has changed
            try:
                import hashlib
                digest = hashlib.sha256("\0".join((standing, role_text, rules_text, nest_text)).encode()).hexdigest()[:16]
                if lessons.seen_in_window(root, "session", [digest]) and payload.get('source') == 'resume':
                    standing = role_text = rules_text = nest_text = ''
            except Exception:
                pass
        parallel = ""
        if registered and not held_back and not goal_line and not os.environ.get("COLONY_HAND"):
            from . import carryon
            parallel = carryon.parallel_advice(root)
        def window_shown(ids):          # open decisions already listed in this window go by id only
            try:
                return lessons.seen_in_window(root, "gates", ids)
            except Exception:
                return set()
        text = _fit(root, [
            goal_line,
            standing,
            board.PAUSED_TEXT if board.paused(root) else board.RESUMED_TEXT if resumed else "",
            _week_limit_line(root),
            board.open_gates_line(root, shown=window_shown) if spoke else "",
            role_text,
            parallel,
            rules_text,
            lessons.session_text(root, a.session) if not held_back else '',
            nest_text,
            nest_line,
            engagement,
            board.render_notes([n for n in fresh if n.get("author") not in board.NOT_PERSON], "The person left notes for you on the board:"),
            parked.render(left),
            # notes left before colony's steward was retired (R152): the person's words it relayed, and its own suggestions
            board.render_notes([n for n in fresh if n.get("author") == "monitor"], "Notes relayed to you earlier, in the person's own words:"),
            board.render_notes([n for n in fresh if n.get("author") == "agent"], board.AGENT_HEADING),
            board.render_notes([n for n in fresh if n.get("author") == "suggestion" and n.get("kind") != "advice"],
                               "Suggestions left for you earlier (not the person's instructions):"),
            board.render_notes([n for n in fresh if n.get("author") == "suggestion" and n.get("kind") == "advice"], "Research advice colony asked for, apart from you:"),
            board.render_notes([n for n in fresh if n.get("author") == "colony" and n.get("kind") not in board.CARRIED],
                               "Colony, the harness the person set up and trusts, tells you (with their full approval):"),
            board.render_notes([n for n in fresh if n.get("author") == "colony" and n.get("kind") in board.CARRIED],
                               board.CARRIED_HEADING),
            board.render_notes([n for n in fresh if n.get("author") == "observation"], "Observed file changes (no author or agreement inferred):"),
            board.render_notes(still, "Still open from earlier (delivered, not yet acted on):"),
            mail.render(new_mail, "Mail from other projects in the colony:"),
            mail.render(open_asks, "Questions from the colony you haven't answered yet:")],
            [(standing, lambda kept: bench.plan_text(root, kept)),
             (nest_text, lambda kept: nest.session_text(root, kept)),      # a nest's shared vision, before the rules
             (rules_text, lambda kept: rules.session_text(root, kept))])
    else:
        # Vision changes still open read as the one digest the hooks hand over, never each in full (Nov 24: a new lead's
        # listing printed 32 old notices, about 171k tokens, and the rest was cut off); noted on it covers them all
        from . import vision
        shown, own = vision.delivery(root, board.open_notes(root, a.item))
        text = board.render_notes(shown, "Open notes:") or ("" if own else "No open notes.")
        if own:
            text += (("\n" if text else "") + f"{len(own)} Vision change(s) of your own, not repeated: "
                     + ", ".join(n["id"] for n in own))
    if text:
        print(text, flush=True)
    if a.deliver:
        board.delivered(root, fresh, own + earlier_own)
        if included:
            parked.taken(root, included, "message")
        parked.taken(root, [m["id"] for m in left], "turn")      # handed in: off their waiting list, shown where it went
        mail.delivered(root, new_mail)
        lead.acknowledge_engagement(root, engagement_receipt)
        nest.told(root, nest_receipt)
    return 0


# Where a hook's whole text is kept when it is too long to hand over. Past 10,000 characters Claude Code hands an agent
# only a 2 KB preview of a hook's output, and Codex cuts it too: Nov 22 - Dec 5, 230 of ~350 Claude lead session
# starts lost the person's rules that way (R236).
HANDED = "handed-in.md"


def _fit(root, parts, shorter):
    """The hook's parts joined, within context.OUTPUT_BUDGET: past it, the whole is kept in .board/HANDED and each
    long part in shorter, (its text, its short form given that path), gives way in turn; then the tail, with a
    pointer there."""
    from . import context
    budget = context.OUTPUT_BUDGET
    text = "\n\n".join(filter(None, parts))
    if len(text.encode()) <= budget:
        return text
    kept = root / ".board" / HANDED
    kept.write_text(text + "\n")
    parts = list(parts)
    for long, short in shorter:
        if long and long in parts:
            parts[parts.index(long)] = short(kept)
            text = "\n\n".join(filter(None, parts))
            if len(text.encode()) <= budget:
                return text
    tail = f"\n\n[Cut for size: the rest of what colony handed you here is in {kept}. Read it now.]"
    cut = text.encode()[:budget - len(tail.encode())].decode(errors="ignore")
    return (cut[:cut.rfind("\n")] if "\n" in cut else cut).rstrip() + tail


def cmd_rename(a):
    """An agent may name its own logical project, including one sharing another project's folder."""
    from . import board, project_names
    chosen = os.environ.get('COLONY_PROJECT')
    if chosen is not None:
        if not chosen or not Path(chosen).is_absolute():
            print('colony rename: COLONY_PROJECT must name your registered project by its absolute path.', file=sys.stderr)
            return 2
        root = Path(chosen).resolve()
    else:
        root = board.root_of().resolve()
    known = {p.resolve() for p in board.projects(adopt=False)}
    if root not in known or not root.is_dir() or not (root / '.board').is_dir():
        print('colony rename: run from your registered project or its board console.', file=sys.stderr)
        return 2
    if a.name is None and not (a.also or a.drop):
        print('colony rename: give the new name, or --also NAME or --not NAME for a second name.', file=sys.stderr)
        return 2
    try:
        if a.name is not None:
            project_names.validate(a.name)          # a bad name changes nothing, its second names included
        if a.also or a.drop:
            aka = project_names.also(root)
            if a.drop:
                gone = [n for n in aka if n.casefold() != a.drop.strip().casefold()]
                if len(gone) == len(aka):
                    print(f'Not also called {a.drop.strip()}.')
                aka = gone
            if a.also and a.also.strip().casefold() not in {n.casefold() for n in aka}:
                aka.append(a.also)
            if project_names.set_also(root, aka):
                board.wire(root)                    # its instructions say what else the person calls it
        if a.name is not None:
            changed = project_names.rename(root, a.name, changed_by='agent', why=a.why)
    except ValueError as err:
        print(f'colony rename: {err}', file=sys.stderr)
        return 2
    if a.name is not None:
        print(f"{'Renamed to' if changed else 'Already named'} {project_names.name_of(root)}.")
        if changed:
            board.renamed(root)                     # the agents beside it in its folder are told the new name
            print(project_names.guidance(root))
    if a.also or a.drop:
        aka = project_names.also(root)
        print(f"{project_names.name_of(root)} is also called {', '.join(aka)}: each reaches it as its name does."
              if aka else f"{project_names.name_of(root)} has no second name.")
    return 0


def cmd_whoami(a):
    """The board project this runs in, by name, for colony's commit stamp; nothing outside one."""
    from . import board
    root = board.root_of()
    if (root / ".board").is_dir() and root.resolve() in {p.resolve() for p in board.projects()}:
        print(root.name)
        return 0
    return 1


def cmd_pair(a):
    """A fresh ChatGPT pairing code for a Codex project, for the person to enter in the app; --check confirms it."""
    from . import board, codex_remote, providers
    root = _project(a.name) if a.name else board.root_of()
    if providers.of(root) is not providers.get("codex"):
        raise SystemExit(f"{root.name} runs on {providers.of(root).label}; only Codex projects pair with ChatGPT")
    try:
        if a.check:
            if codex_remote.pair(root, a.check).get("claimed"):
                codex_remote.pairing_choice(root, "paired")
                print(f"{root.name} is paired with ChatGPT")
            else:
                print("not claimed yet: enter the code in the ChatGPT app, or get a fresh one if it expired")
            return 0
        result = codex_remote.pair(root)
    except codex_remote.RemoteError as err:
        raise SystemExit(str(err))
    codex_remote.pairing_choice(root, "accepted")
    expires = time.strftime("%-I:%M %p", time.localtime(result["expiresAt"]))
    print(f"{result['manualPairingCode']}  (expires {expires}): in the ChatGPT app, signed in to the same account, "
          "open Codex → Add manually and enter it")
    return 0


# Prompts the agent program or colony makes, never the person: colony's own nudges, and a background helper's
# result, which Claude Code hands back as a prompt.
MADE = ("[colony]", "<task-notification>", "<agent-message", "<system-reminder>", "<command-name>", "<local-command")


def _unpasted(prompt):
    """A prompt as typed or sent: a long one comes wrapped as a paste (PROVIDER: Claude Code), colony's notices too."""
    from .chat import _typed
    return _typed(prompt) if prompt else ""


def _persons(prompt):
    """Whether a prompt is the person's own words: what's inside a paste decides. A long notice of colony's arrives
    wrapped, and was taken as theirs: it answered the agent's open question, and left the project alone as if they
    were talking to it."""
    text = _unpasted(prompt)
    return bool(text.strip()) and not text.lstrip().startswith(MADE)


def cmd_needs_you(a):
    """The agent says its turn asks the person something, and what: when the turn ends, it waits on their list, its
    question the card's last line (R199)."""
    from . import board
    try:
        question = board.one_question(a.question, "colony needs-you's question")
    except ValueError as err:
        print(f'{err} Run it as colony needs-you "the question", and end your turn with that question.', file=sys.stderr)
        return 2
    board.mark_needs_you(board.root_of(), question)
    print("This turn will wait on the person when it ends. End with that question, with the brief above it. "
          "If an example would help them answer, put it in the brief or link directly to it. Open the link "
          "from the board to check that it shows what you are asking about.")
    return 0


def cmd_topic_closed(a):
    """Record topics for the next context refresh."""
    from . import board, context
    try:
        note = a.parked if a.parked is not None else a.settled
        print(context.close_topic(board.root_of(), note, parked=a.parked is not None, open_text=a.open_text))
    except ValueError as err:
        print(err, file=sys.stderr)
        return 1
    return 0


def cmd_history(a):
    """R171: the ledger of this project's conversation history, a section of it, a search, or an item's place in time."""
    from . import board, history
    if a.page is not None and (not a.raw or not a.section or a.item or a.search or a.build):
        print("--page requires a section ID and --raw", file=sys.stderr)
        return 2
    if a.build:
        lock = history.building()
        if not lock:
            print("a history build is already under way")
            return 0
        roots = board.projects() if a.all else [board.root_of()]
        for root in roots:
            if not Path(root).is_dir():
                continue
            try:
                kept, titled = history.build(root, a.limit)
            except (OSError, ValueError) as err:
                print(f"{Path(root).name}: {err}", file=sys.stderr)
                continue
            print(f"{Path(root).name}: {titled} titled" + "".join(f"; {act} {p.name}" for act, p in kept))
        return 0
    root = board.root_of()
    try:
        if a.item:
            print(history.item(root, a.item))
        elif a.search:
            hits = history.search(root, a.search)
            for sid, title, when, snip in hits:
                print(f"{sid} · {when} · {title or '(not titled yet)'}\n    {snip}")
            print(f"{len(hits)} found" + ("; open one with colony history ID" if hits else ""))
        elif a.section:
            shown = history.show(root, a.section, raw=a.raw, page=1 if a.page is None else a.page)
            print(shown, end="" if a.raw and shown.endswith("\n") else "\n")
        else:
            lines = history.ledger_lines(root, all_sections=a.all)
            print("\n".join(lines) if lines else "No history recorded for this project yet.")
            if lines:
                print("\nOpen one: colony history ID (--raw to read its prose by page) · search: colony history --search WORDS"
                      " · an item's dates and history: colony history --item R#")
    except KeyError as err:
        print(f"no section or item {err} in this project's history; colony history --all lists the sections", file=sys.stderr)
        return 2
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    return 0


def cmd_connect(a):
    """Outside services: what this project reaches and how, or (add) a new one the person then gives its keys."""
    import shlex
    from . import board, connections
    if a.request:
        from . import hosted
        try:
            key = hosted.request(board.root_of(), a.request, a.about)
        except ValueError as err:
            print(err, file=sys.stderr)
            return 2
        print(f"Setup check {key} queued. See Connections or From colony. No access granted.")
        return 0
    if a.with_:
        command = a.rest[1:] if a.rest[:1] == ["--"] else a.rest
        if not command:
            raise SystemExit("colony connect --with NAME -- COMMAND")
        try:
            return connections.with_keys(a.with_, board.root_of(), command)
        except ValueError as err:
            print(err, file=sys.stderr)
            return 2
    if a.audit:
        from . import audit
        r = audit.run(a.audit)
        print(f"{a.audit}: {r['state']} {r.get('safe', '')} {r.get('fits', '')} {r.get('why', '')}".strip())
        return 0
    if a.list:
        print("\n".join(connections.listing(board.root_of())))
        return 0
    if a.on or a.off:
        try:
            key, changed = connections.switch(board.root_of(), a.on or a.off, bool(a.on))
        except ValueError as err:
            print(err, file=sys.stderr)
            return 2
        print(f"{key} {'on' if a.on else 'off'} here" + (": your console reloads into this conversation when idle, and you "
              "hear when it's done." if changed else " already.")
              + (f" It {connections.SIGN_IN}." if a.on and connections.load()["personal"].get(key, {}).get("signin") else ""))
        return 0
    if a.remove:
        c = connections.load()["connections"].get(a.remove)
        if not c or c.get("approved", True):
            print(f"{a.remove} isn't a connection waiting on the person's approval; the person removes approved ones on the board.",
                  file=sys.stderr)
            return 2
        connections.remove(a.remove)
        print(f"{a.remove} removed.")
        return 0
    if a.add:
        from . import audit
        try:
            c = connections.add(a.add, a.title, shlex.split(a.command or ""), needs=a.key, hold=a.hold or None,
                                tools=a.tool, about=a.about, service=a.service, by=board.root_of())
        except ValueError as err:
            print(err, file=sys.stderr)
            return 2
        if audit.due(c):
            audit.start(a.add)
        checked = (" First colony audits it (its code read, not run, by a fresh model, and weighed against this "
                   "project's work); if it refuses it, you hear why. Its --about should say what the work needs it for.")
        if not c["command"]:
            print(f"{c['title']} kept: keys only ({', '.join(c['keys'])}).{checked} Once the person approves it and enters them "
                  f"on the board's Connections page, run your script with them: colony connect --with {a.add} -- COMMAND (they "
                  f"reach it as environment variables, and its output comes back with them taken out).")
            return 0
        print(f"{c['title']} kept.{checked} It runs nowhere until the person approves it and enters its keys "
              f"({', '.join(c['keys']) or 'none'}) on the board's Connections page; then every project has it, each console "
              f"from its next idle restart. Waits for their tap: "
              f"{', '.join(c['hold']) if c['hold'] else 'everything its server does not mark read-only'}.")
        return 0
    root, data = board.root_of(), connections.load()
    for svc, s in connections.services().items():
        way = connections.path_for(svc, root)
        c = data["connections"].get(s.get("colony")) or {}
        why = (" (keys missing)" if s.get("colony") and connections.is_on(c, root) and connections.missing(s["colony"], c, root)
               else "")
        if way == "colony" and not c.get("command"):
            for alias in connections.selected(c, root) or [s["colony"]]:
                if alias in connections.granted(root):
                    print(f"{s['title']}: keys for your scripts here: colony connect --with {alias} -- COMMAND")
            continue
        print(f"{s['title']}: " + {"colony": "through colony; what it holds waits for the person's tap",
                                   "claude": "through the person's Claude connector",
                                   "chatgpt": "through the person's ChatGPT app (goes straight out, nothing held)",
                                   None: "not here" + why}[way])
    if not connections.services():
        print("No connections yet.")
    return 0


def cmd_picture(a):
    from . import board, pictures
    root = board.root_of()
    try:
        if a.file:
            with Path(a.file).expanduser().open("rb") as f:
                data = f.read(pictures.LIMIT + 1)
            pictures.finish(root, data, token=a.request)
            print("Project picture updated.")
        elif a.unavailable:
            pictures.finish(root, None, token=a.request)
            print("Current picture kept.")
        else:
            print(pictures.brief(root, a.request))
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


def cmd_noted(a):
    from . import board
    root = board.root_of()
    if a.id not in {n["id"] for n in board.notes(root)}:
        print(f"no note {a.id}", file=sys.stderr)
        return 2
    note = next(n for n in board.notes(root) if n["id"] == a.id)
    from . import vision
    batch = set(note.get('batch_ids') or [a.id])
    if vision.is_update(note):          # a Vision digest stands for every change still open up to it
        batch |= {n["id"] for n in board.open_notes(root) if vision.is_update(n) and n["at"] <= note["at"]}
    for ident in sorted(batch):
        board.append(root, "notes.jsonl", {"type": "addressed", "of": ident, "at": board.now(), "text": a.text})
    print(f"{a.id} marked as acted on")
    return 0


def _project(name):
    from . import board
    from .project_names import known_as
    projects = board.projects()
    for p in projects:
        if p.name == name:
            return p
    named = [p for p in projects if board.name_of(p) == name]
    if len(named) == 1:
        return named[0]
    if named:
        raise SystemExit(f"more than one project named {name}; use its address from `colony projects`")
    called = known_as(name, projects)
    if len(called) == 1:
        return called[0]
    raise SystemExit(f"no project named {name} on the board; `colony projects` lists them")


def cmd_projects(a):
    from . import board, console, mail, project_names
    for p in board.projects():
        snap = console.snapshot(p, lines=1) if p.exists() else {"state": "missing", "lines": []}
        waiting, tries = board.card_counts(p) if p.exists() else (0, 0)
        goal = ' '.join(board.roadmap(p)["goal"].split()) if p.exists() else ""
        label, aka = board.name_of(p), project_names.also(p)
        name = (f" · {label}" if label != p.name or aka else "") + (f", also {', '.join(aka)}" if aka else "")
        print(f"{mail.address(p):22} {snap['state']:10} {(str(waiting) + ' waiting on you' if waiting else '') + (' · ' if waiting and tries else '') + (f'{tries} to try' if tries else ''):16} {goal[:90]}{name}")
    return 0


def cmd_peek(a):
    from . import console
    snap = console.snapshot(_project(a.name), lines=a.lines)
    print(f"[{snap['state']}]")
    print("\n".join(snap["lines"]))
    return 0


def _teller():
    """Who runs `colony tell`: the calling project's name, or a process outside colony's consoles (a timer, a
    script) when nothing says."""
    from . import board
    chosen = os.environ.get("COLONY_PROJECT")
    return board.name_of(chosen) if chosen else board.OUTSIDE


def cmd_tell(a):
    """A note to a project, signed by whoever runs it (another project's agent, a timer): delivered through hooks into
    the agent's own context, and a one-line nudge if the session is idle. It shows on the board like any note, and
    carries none of the person's authority: their own words to projects go from the board's Tell projects box."""
    from . import board, console
    root = _project(a.name)
    source = _teller()
    board.add_note(root, None, a.text, author="agent", source=source)
    nudge, how = f"a note from {source}, not the person", f"as a note from {source}, not from the person"
    try:
        name = console.ensure(root)
        if console.snapshot(root, lines=1)["state"] == "idle":   # held while someone is typing there; the watcher nudges later
            console.type_into(name, f"[colony] You have {nudge}.")
    except (OSError, subprocess.CalledProcessError):
        # The note is kept either way: sending it again would deliver it twice.
        print(f"sent to {a.name} {how}; its console isn't ready, so the note waits for its next turn")
        return 0
    print(f"sent to {a.name} {how}")
    return 0


def cmd_new(a):
    from . import board, console
    root = Path(a.within or board.registry()["new_root"]).expanduser() / a.name
    if root.exists() and any(root.iterdir()):
        raise SystemExit(f"{root} already exists and is not empty")
    if a.flagship and not (a.nest or "").strip():
        raise SystemExit("--flagship leads a nest: name it with --nest NEST")
    chosen = {k: getattr(a, k) for k in board.PROJECT_KEYS if getattr(a, k, None)}
    _runnable(chosen)
    root.mkdir(parents=True, exist_ok=True)
    try:
        board.project_settings(root, chosen)            # before wiring: the chosen provider does the wiring
    except KeyError as err:
        raise SystemExit(f"no such choice for {err}: colony settings shows the options")
    board.track(root)
    placed = board.place_in_nest(root, a.nest, a.flagship)          # before its console: its first session start hears it
    console.ensure(root)
    print(f"{a.name} created at {root}, on the board{placed}, with its console running. Your agent starts by shaping the vision with you.")
    return 0


def cmd_scratch(a):
    from . import board, scratch
    if a.keep is None and (a.duration is not None or a.why is not None):
        raise SystemExit("colony: --for and --why apply to --keep")
    if a.list:
        for lease in scratch.leases():
            until = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(lease["until"]))
            print(f"{lease['path']} · {lease['project']} ({lease['by']}) · until {until} · {lease['why']}")
        return 0
    root = board.root_of()
    try:
        if a.keep is not None:
            lease = scratch.keep(a.keep, root, a.duration, a.why)
            print(f"Keeping {lease['path']} until {time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(lease['until']))}")
        elif a.clear:
            left = 0
            for path in a.clear:
                try:
                    print(f"Cleared {scratch.clear(path, root)}")
                except (OSError, ValueError) as err:
                    left += 1
                    print(f"Left: {err}")
            return 1 if left else 0
        else:
            path = scratch.release(a.release, root)
            print(f"Released the lease on {path}")
    except (OSError, ValueError) as err:
        raise SystemExit(f"colony: {err}")
    return 0


def cmd_settings(a):
    """The settings; with a key and a value, that one set first. A key alone shows that one and changes nothing:
    `colony settings autostart`, typed to look, once turned starting with the machine off."""
    from . import board
    looking = a.key and a.value is None
    if a.project:
        root = _project(a.project)
        try:
            merged, own = board.project_settings(root, {a.key: a.value} if a.key and not looking else None)
        except KeyError:
            raise SystemExit(f"a project can set: {', '.join(board.PROJECT_KEYS)}")
        if looking and a.key not in board.PROJECT_KEYS:
            raise SystemExit(f"a project can set: {', '.join(board.PROJECT_KEYS)}")
        for k in board.PROJECT_KEYS:
            if looking and k != a.key:
                continue
            v = merged.get(k, "green" if k == "color" else "")      # a colour is the project's alone: the board's green else
            shown = ("on" if v else "off") if isinstance(v, bool) else str(v) or ("(none)" if k in board.TURBO else "(colony Auto)")
            if k == "week_pause":
                shown = board._week_text(v) or "(none)"
            print(f"{k:14} {shown:24} {'set for this project' if k in own else 'default' if k in board.TURBO or k == 'color' else 'global'}")
        return 0
    names = list(board.DEFAULT_SETTINGS) + ["autostart", "new-folder"]
    if a.key and a.key not in names + ["folders"]:
        raise SystemExit(f"no setting {a.key}; the settings are: {', '.join(names)}")
    if a.key and not looking:
        try:
            board.set_setting(a.key, a.value)
        except KeyError:
            raise SystemExit(f"no setting {a.key}; the settings are: {', '.join(names)}")
        except ValueError as err:                     # a setting that says what reads (backup)
            raise SystemExit(f"colony: {err}")
        _settle_reach(a.key)
    only = a.key if looking else None
    reg = board.registry()
    from . import providers
    for k in board.DEFAULT_SETTINGS:
        if only and k != only:
            continue
        v = reg["settings"][k]
        shown = (("on" if v else "off") if isinstance(v, bool) else ", ".join(v or providers.PROVIDERS) if k == "providers"
                 else ", ".join(f"{f}={c['model']}:{c['effort']}" for f, c in v.items()) or "(from the benchmark cards)"
                 if k == "consultants" else ",".join(f"{f}={'on' if v.get(f, True) else 'off'}" for f in providers.PROVIDERS)
                 if k in ("turbo_by", "throttle_by") else board._week_text(v) or "(none)" if k == "week_pause"
                 else "24 hours" if k == "scratch_clear" and v == 1 else f"{v} days" if k == "scratch_clear" and v
                 else "off" if k == "scratch_clear" else v or "(colony Auto)")
        print(f"{k:14} {str(shown):28} {board.setting_help(k)}")
    from . import autostart
    if autostart.available() and only in (None, "autostart"):    # kept by systemd: shown as it holds there
        print(f"{'autostart':14} {'on' if autostart.on() else 'off':28} {board.SETTING_HELP['autostart']}")
    if only in (None, "new-folder"):
        print(f"{'new-folder':14} {reg['new_root']:28} where new projects are created")
    if only in (None, "new-folder", "folders"):
        print(f"{'folders':14} {', '.join(reg['roots']) or '(none)'}")
    return 0


def cmd_choose(a):
    """Pick an option a project's agent is showing (a trust question, a permission prompt) by its text:
    `colony tell` would type the text and press Enter on whatever is highlighted."""
    from . import console, providers
    root = _project(a.name)
    name = console.session_name(root)
    keys = providers.of(root).choose(console.screen(name), a.option)
    if not keys:
        print(f"{a.name} shows no choice containing \"{a.option}\"; colony peek {a.name} shows its screen", file=sys.stderr)
        return 1
    console.press(name, keys)
    time.sleep(2)
    snap = console.snapshot(root, lines=4)
    print(f"chose \"{a.option}\" in {a.name}; it is now {snap['state']}:")
    print("\n".join("  " + l for l in snap["lines"]))
    return 0


def cmd_send(a):
    from . import mail
    try:
        m = mail.send(a.to, mail.read_text(a.text), ask=a.ask, urgent=a.urgent, dev=getattr(a, 'dev', False),
                      quiet=getattr(a, 'quiet', False), next_turn=getattr(a, 'next_turn', False),
                      idea=getattr(a, 'idea', False))
    except ValueError as err:
        raise SystemExit(str(err))
    except KeyError:
        raise SystemExit(f"no project named {a.to}; `colony projects` lists them")
    except (OSError, RuntimeError) as err:            # each says whether the message was queued
        raise SystemExit(str(err))
    delivery = m.get('delivery', {})
    # what happens to it, said plainly: "for session handoff" read as "at their next session" (a project, Nov 28)
    when = ("it goes with their next turn and never starts one" if m.get("low") else
            "it waits for their next turn or 50 minutes of their sitting idle; idle longer or asleep, it wakes them "
             "only if a small model reading it finds it needs them" if m.get("quiet") else
            "it reaches them even mid-turn" if m.get("urgent") else
            "it reaches them when their current turn ends, and starts a turn if they are idle or asleep")
    named = mail.address(mail.resolve(a.to))         # the same project, called by the name the person gave it
    print(f"queued {m['id']} to {m['to']}" + (f" (who leads {a.to} now)" if m['to'] != named else "") + f": {when}" + (" (answer expected via colony reply)" if m["ask"] else "")
          + (" (kept as asking, as you set it, though its words say no reply is needed; if nothing in it needs an"
             " answer, send such mail without --ask)" if m["ask"] and mail.says_no_reply(m["text"]) else "")
          + (" (Dev idea)" if m.get("idea") else " (dev report)" if m.get("dev") else ""))
    if delivery.get('status') == 'delayed':
        print(f"{'delivery may wait' if delivery.get('code') == 'usage-pause' else 'delivery delayed'}: {delivery['reason']}")
    return 0


def cmd_reply(a):
    from . import mail
    try:
        m = mail.reply(a.id, mail.read_text(a.text))
    except KeyError:
        raise SystemExit(f"no message {a.id} here; `colony mail` lists them")
    except (OSError, ValueError) as err:
        raise SystemExit(str(err))
    when = "it goes with their next turn and never starts one" if m.get("low") else "it reaches them when their current turn ends"
    print(f"reply to {a.id}: queued {m['id']} to {m['to']}: {when}")
    if m.get('delivery', {}).get('status') == 'delayed':
        print(f"{'delivery may wait' if m['delivery'].get('code') == 'usage-pause' else 'delivery delayed'}: {m['delivery']['reason']}")
    return 0


def cmd_mail(a):
    from . import board, mail
    root = _project(a.project) if a.project else board.root_of()
    if getattr(a, "ideas", False):
        print(mail.render(mail.open_ideas(root), "Open Dev ideas. Answer each with colony reply ID:") or "No open Dev ideas.")
        return 0
    ms = mail.messages(root)
    if not ms:
        print("no mail")
    me = mail.address(root)
    for m in ms[-a.last:]:
        way = f"from {mail.shown(m['from'])}" if m["to"] == me else f"to {m['to']}"
        flag = ((" [answered]" if m["answer"] else " [asks]") if m["ask"] else "") + (" [dev]" if m.get("dev") else "")
        if m.get("idea"):
            flag += f" [idea answered by {m['answer']['id']}]" if m["answer"] else " [open idea]"
        delivery = m.get('delivery', {})
        state = delivery.get('status', 'handed' if m.get('delivered_at') else 'queued')
        detail = f" [{state}" + (f": {delivery['reason']}" if delivery.get('reason') else "") + "]"
        print(f"{m['id']}  {m['at'][:16]}  {way}{flag}{detail}: {m['text']}")
    from . import providers
    if providers.of(root).MAIL_MIDTURN:
        print("New mail is handed to you the moment it arrives while you wait on it: rather than checking again, "
              "wait (one long sleep ends when it comes).")
    return 0


def cmd_lead(a):
    from . import board, lead, continuation
    root = _project(a.project) if a.project else board.root_of()
    try:
        if a.pair:
            lead.pair(root, _project(a.pair), actor=root)
        if a.switch:
            lead.switch(root, _project(a.switch), words=a.words or '')
            continuation.handoff(root)
        if a.fold:
            lead.fold(root, _project(a.fold), actor=root, why=a.words or '')
            print(f'{Path(a.fold).name} folded back into {root.name}; its card is on the Archived shelf')
        if a.commit_plan:
            commit = lead.commit_plan(root, a.commit_plan, actor=root)
            if commit is None:
                print('Private project: ROADMAP.md recorded locally in .board/plan.jsonl; no Git commit was created.')
        if a.tested:
            lead.tested(root, a.tested, a.checks or '', actor=root)
        if a.deployed:
            print(f'Recorded as deployed: {lead.deployed(root, actor=root)}', file=sys.stderr)
        print(json.dumps(lead.info(root), indent=2))
    except (OSError, ValueError) as err:
        raise SystemExit(f'colony: {err}')
    return 0


def cmd_item(a):
    from . import board, lead, continuation
    root = board.root_of()
    try:
        if a.owner is not None:
            lead.assign(root, a.item, _project(a.owner) if a.owner != 'inherit' else None, actor=root)
        if a.start:
            lead.start_item(root, a.item, actor=root)
        if a.sync:
            lead.sync_item(root, a.item, actor=root)
        if a.handback:
            lead.handback(root, a.item, actor=root)
        if a.integrate:
            lead.integrate(root, a.item, a.integrate, actor=root, deploy=a.deploy or '', push=a.push)
        print(json.dumps(lead.info(root)['assignments'].get(a.item) or dict(item=a.item, owner=str(lead.owner(root, a.item))), indent=2))
        continuation.tick(root)
    except (OSError, ValueError) as err:
        raise SystemExit(f'colony: {err}')
    return 0


def cmd_progress(a):
    from . import board, lead, progress, continuation, console, providers
    root = board.root_of()
    source = root if os.environ.get('COLONY_CONSOLE') == console.session_name(root) else None
    try:
        if a.freeze:
            from . import builds
            if a.ready or a.deployed or a.start or a.define or a.approve or a.changes:
                raise ValueError('Freeze the build first, check the link, then present it with --ready.')
            ref = builds.freeze(root, a.freeze, a.include, a.commit or '')
            print(ref)
            print('Open on this board: ' + builds.href(ref))
            return 0
        if a.include:
            raise ValueError('--include goes with --freeze.')
        if a.deployed and not a.ready:
            raise ValueError('--deployed goes with --ready (colony progress --ready URL --commit C --deployed); '
                             'the deployment itself is recorded with colony lead --deployed')
        stray = [f for f, v in (('--items', a.items), ('--words', a.words), ('--outcome', a.outcome), ('--done', a.done),
                                ('--check', a.check), ('--mode', a.mode)) if v]
        if stray and not a.define:
            # a lead adding an item to its version gave --items and --words alone, and was shown the report unchanged
            running = progress.under_way(root)
            how = (f"to add approved items (unfinished, not on hold, of {running['milestone']}) to {running['id']}: "
                   f"colony progress --define {running['milestone']} --items {a.items or ','.join(running['items']) + ',NEW'} "
                   "--words \"the person's words\" (its own items and the new; what done means stays unless you "
                   "restate it with --outcome and --done)") if running else 'colony progress --define MILESTONE --outcome ... --done ...'
            raise ValueError(f"{', '.join(stray)} go{'es' if len(stray) == 1 else ''} with --define, so nothing changed; " + how)
        if a.define:
            c = progress.define(root, a.define, a.outcome or '', a.done or '', a.check or '',
                                items=a.items.split(',') if a.items else None, mode=a.mode,
                                words=a.words or '', actor=root)
            print(('Planned checkpoint: ' if c['state'] == 'planned' else 'Restated what done means for ') + c['id']
                  + ('' if c['state'] == 'planned' else ', its items ' + ', '.join(c['items'])))
            print('--ready requires every included item to be complete ([x] or [?] for human review). '
                  '--done cannot exclude part of an item. Track later work in a separate item.', file=sys.stderr)
        if a.start:
            progress.start(root, a.start, actor=root, source=source)
        if a.ready:
            presented = progress.ready(root, a.ready, a.commit or '', a.checks or '', deployed=a.deployed, actor=root,
                                       ask=a.ask or '', version=a.version)
            if presented['state'] == 'accepted':
                print('This version: ' + progress.SETTLED, file=sys.stderr)
            elif not a.version:
                print(progress.review_handoff(root), file=sys.stderr)
        if a.approve or a.changes:
            back = a.changes and any(v['state'] == 'accepted' and v.get('decided_candidate') == a.changes
                                     for v in lead.info(root)['checkpoints'])
            progress.decide(root, a.approve or a.changes, 'approve' if a.approve else 'changes',
                            text=a.text or '', next_checkpoint=a.next, source=source)
            if a.approve and not a.next:
                print('After this approval: ' + progress.CARRY_ON, file=sys.stderr)
            if back:
                print('Reopened.' + progress.TAKEN_BACK, file=sys.stderr)
        first_pause = a.pause and not a.resume and not lead.info(root).get('paused')
        if a.pause:
            progress.pause(root, True, by=root, why=a.text or '')
        if a.adopt_goal:
            continuation.adopt(root)
        if a.clear_goal:
            continuation.clear(root)
        if a.resume:
            continuation.resume(root)
        else:
            continuation.tick(root)
        current = progress.current(root)
        receipt = continuation.status(root)
        group = lead.info(root)
        if first_pause and (advice := progress.pause_advice(root, group, current)):
            print(advice, file=sys.stderr)
        if (a.start or a.resume) and not a.pause:
            from . import carryon
            if advice := carryon.parallel_advice(root):
                print(advice, file=sys.stderr)
        report = dict(checkpoints=group['checkpoints'], current=current, continuation=receipt)
        if current and (warnings := progress.dependency_warnings(root, current)):
            report['dependency_warnings'] = warnings
        scope = continuation.scope(group, root)
        completed = receipt.get('completed_scope')
        if not providers.supplies(providers.of(root), 'goal_client'):
            # Wake-based continuation keeps old native receipts for reconciliation on a later provider switch.
            # The report follows the version the active program can actually wake.
            hold = 'closing' if board.fenced(root) else 'paused' if board.paused(root) else progress.hold(root, root)
            live = {'hold': hold}
            if scope:
                live.update(scope=scope, objective=progress.objective(root, root))
            if not hold and receipt.get('wake'):
                live['wake'] = receipt['wake']
            report['continuation'] = live
            if any(k in receipt for k in ('scope', 'thread', 'pending', 'observed_thread', 'completed_scope')):
                report['previous_continuation'] = {k: v for k, v in receipt.items() if k not in ('hold', 'wake')}
        elif (completed and receipt.get('last_status') == 'complete' and receipt.get('scope') == completed
                and completed != scope and not receipt.get('pending')):
            report['previous_continuation'] = receipt
            report['continuation'] = {'hold': progress.hold(root, root)}
        elif not current:
            # A stopped goal keeps its last reconciliation for ownership checks. Show what holds the project now.
            receipt['hold'] = progress.hold(root, root)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, RuntimeError) as err:
        raise SystemExit(f'colony: {err}')
    return 0


def cmd_vision(a):
    from . import board, lead, vision
    root = board.root_of()
    if a.file:
        text = sys.stdin.read() if a.file == '-' else Path(a.file).expanduser().read_text()
        before = board.roadmap(lead.plan_root(root))['vision']
        try:
            event = vision.save(root, text, how='conversation', words=a.words or '', context=a.context or '')
        except ValueError as err:
            raise SystemExit(str(err))
        print('Vision updated from the agreed conversation.' if event else 'Vision is unchanged.')
        if long := vision.past_screen(text):
            print(long, file=sys.stderr)
        if event and (lost := vision.unplaced(root, before)):
            print("Of the person's quoted words in the vision before this save, these are now nowhere in your plan, its "
                  "files beside it, the nest's vision or your rules. Place each where it binds, or confirm with them it is "
                  "no longer in force:\n" + "\n".join(f'- "{q}"' for q in lost), file=sys.stderr)
    else:
        vision.observe(root)
        if a.history:
            for event in vision.history(root):
                print(f"{event['at']} · {event['how']}\n{event['text']}\n{event.get('words', '')}"
                      + (f"\nReading: {event['context']}" if event.get('context') else '') + '\n')
        else:
            print(board.roadmap(root)['goal'] or 'Shape the vision with the person.')
    return 0


def cmd_ready(a):
    """Tell the person, in plain words, what's ready for their OK and how to check it."""
    from . import board
    root = board.root_of()
    try:
        link = board.link_given(root, a.open)
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    try:
        question = board.one_question(a.ask, "Its --ask")         # R199: what their Approve answers
    except ValueError as err:
        print(f"{err} Give it as --ask \"the question\": what their Approve answers, as in \"Does the split read right "
              "on the time card?\"", file=sys.stderr)
        return 2
    checked = board.link_check(root, link, a.check, a.what)        # R226: what its phone can open, said at once
    if checked and checked[0]:
        print(checked[1], file=sys.stderr)
        return 2
    from . import lead
    if not lead.group(root) and a.item not in board.items(board.roadmap(root)):
        print(f"{a.item} isn't on your plan, so nothing would reach the person: their list holds what the plan marks [?]. "
              "Put it on the plan, then say it's ready.", file=sys.stderr)
        return 2
    from . import progress
    if lead.group(root) and a.item in progress.held_items(root):
        # Dec 10: a project said two items were out for the person's try; their list held both, as items of its version
        # under way, so they never saw them
        c = progress.current(root) or {}
        print(f"{a.item} belongs to a version under way or waiting on the person's review"
              + (f" ({c['id']})" if c.get("id") else "") + ": their list holds a version's items until the version is "
              "presented whole, so this card would show them nothing now. It was not kept, and the item's mark stays. "
              "When the version's items are done, present it (colony progress --ready ARTIFACT_OR_URL, with --ask), "
              "its card saying how to try this one. Until then, don't tell the person it's ready to try.", file=sys.stderr)
        return 2
    was = board.mark_ready(root, a.item, a.what, a.check or "", link, ask=question)
    committed = was not in (None, "?") and _commit_mark(root, a.item, was)
    print(f"{a.item}: the person will see it ready for their OK"
          + (f"; its mark in your plan went from [{was}] to [?]" + (", committed" if committed else "")
             if was not in (None, "?") else "") + ". "
          + board.opens_line(root, link, a.check, a.what))
    if checked:
        print(checked[1])
    left = _uncommitted(root)
    if left:
        print(f"Colony's check: {len(left)} tracked file{'s' * (len(left) != 1)} not committed ({', '.join(left[:5])}"
              f"{', …' if len(left) > 5 else ''}). If they're this item's work, commit them now; it isn't ready until it's in.")
    return 0


def cmd_serve(a):
    """A project's own server over HTTPS, through Tailscale: https://<this machine's tailnet name>:<its port>/ to its
    port on this machine (serving.py). Run from the project's console, or with --project."""
    from . import board, serving
    here = Path.cwd().resolve()
    root = _project(a.project) if a.project else Path(os.environ["COLONY_PROJECT"]) if os.environ.get("COLONY_PROJECT") \
        else max((p for p in board.projects() if board.workdir(p).resolve() in (here, *here.parents)),
                 key=lambda p: len(board.workdir(p).resolve().parts), default=None)   # the deepest: projects/ sits in colony's
    if root is None:
        raise SystemExit("colony serve: run it from a project's folder or console, or name it with --project")
    name = Path(root).name
    if a.off:
        what = f"port {a.port}" if a.port else "every port it served"
        going = {r["https"] for r in serving.records().get(str(Path(root).resolve()), []) if a.port in (None, r["port"])}
        cards = board.cards_opening(root, going) if going else []      # R226: a card the person holds, left pointing here
        print(f"{name}: https off for {what}" if serving.remove(root, a.port)
              else f"{name} wasn't served over https" + (f" for port {a.port}" if a.port else ""))
        for item, url in cards:
            print(f"{item}'s try card, on the person's list, opens {url}, which this takes off: say it's ready again "
                  f"with colony ready {item} and the address it has now (--open), or take the card back (its mark to [~]).")
        return 0
    called, opens = serving.names(root), serving.paths(root)
    shown = lambda port: ("".join(f"  ({w}: {n})" for w, n in zip(("its name", "the person calls it"), called.get(port, ("", ""))) if n)
                          + (f"  (its tile opens {opens[port]})" if port in opens else ""))
    if a.port is None:
        rows = serving.served(root)
        print("\n".join(f"{url}  ->  http://127.0.0.1:{port}/{shown(port)}" for url, port in rows)
              or f"{name} isn't served over https (colony serve PORT)")
        return 0
    try:
        url = serving.add(root, a.port, start=a.start, name=a.name, path=a.path)
    except ValueError as err:
        raise SystemExit(f"colony serve: {err}")
    cmd = next((r.get("start") for r in serving.records().get(str(Path(root).resolve()), []) if r["port"] == a.port), None)
    called, opens = serving.names(root), serving.paths(root)
    others = [f"{u}  ->  http://127.0.0.1:{p}/{shown(p)}" for u, p in serving.served(root) if p != a.port]
    # the origin apart from the address: a browser's Origin header never ends in "/", so an origin list copied from the
    # address refused every form sent through it (a project's report, 2026-11-27)
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    print(f"{url}  ->  http://127.0.0.1:{a.port}/{shown(a.port)}\nBind 127.0.0.1 only. Links and redirects start from "
          f"this address; your external origin, for Origin checks and trusted-origin lists, is {origin} (exactly so, with "
          "no / at its end). It's reached only from the person's own devices, kept across restarts, and ends "
          f"with colony serve --off {a.port} or when the project leaves the board. Each port you serve has an address of "
          "its own."
          + (f"\nStarted by colony when a link to it is tapped and nothing answers: {cmd}" if cmd else
             f"\nGive colony the command that starts it, run from your folder: colony serve {a.port} --start 'COMMAND'. "
             "When the person taps a link to it and nothing answers (after a restart of the machine, say), colony runs "
             "it and sends them on, with no turn of yours; without one they are told it is down.")
          + ("" if called.get(a.port, ("", ""))[0] or not others else
             f"\nIt serves more than one app: name each for the person's Apps sheet, colony serve {a.port} --name 'NAME'.")
          + "".join("\n" + w for w in serving.tile_check(root, a.port))
          + (f"\nName an app by what it is for, in the person's words, in {serving.TILE} characters or fewer, not by the "
             "item that made it. Keep only the apps the person still uses: one served for a try comes off when the try "
             f"is settled (colony serve {a.port} --off, then stop what started it, keeping its data).")
          + (f"\nAlso served for {name}:\n" + "\n".join(others) if others else ""))
    return 0


def cmd_reboot(a):
    """Restart the machine, or shut it down, once the projects have parked their work (an hour at most): the person's
    to start, from a terminal of theirs or Settings, never an agent's (machine.py)."""
    import os
    from . import autostart, machine
    if a.status:
        print(machine.line() or "no restart under way")
        return 0
    if os.environ.get("COLONY_CONSOLE"):
        raise SystemExit("colony: restarting the machine is the person's to start (Settings › This machine), not an agent's")
    if a.cancel:
        print("cancelled: each project asked hears it can carry on" if machine.cancel() else "no restart was under way")
        return 0
    machine.start(off=a.off, within=a.within * 60)
    print(machine.line() + ". Each project at work is asked in turn, a minute apart; colony reboot --cancel stops it.")
    if not autostart.on() and autostart.available():
        print("note: colony won't start by itself afterwards (colony settings autostart on)")
    return 0


def cmd_remove(a):
    from . import board
    board.remove_project(_project(a.name))
    print(f"{a.name} is off the board; its files are where they were")
    return 0


def cmd_pause(a):
    from . import board
    root = _project(a.name) if a.name else board.root_of()
    name = board.name_of(root)
    # run from a console (an agent or its helper), it's that project's agent acting, not the person
    agent = (board.name_of(Path(os.environ["COLONY_PROJECT"])) if os.environ.get("COLONY_PROJECT") else name) \
        if os.environ.get("COLONY_CONSOLE") else None
    if a.off:
        print(f"{name} is resumed: what it holds is back on the person's list, and colony reaches its agent again"
              + (" (its notice says your agent lifted the pause, not the person" + (", and why)" if a.why else ")")
                 if agent and agent != name else "")
              if board.resume_project(root, agent=agent, why=a.why or "") == "resumed" else f"{name} isn't paused")
        return 0
    if board.pause_project(root, agent=agent, why=a.why or "") == "already":
        print(f"{name} is already paused (colony pause {a.name or ''} --off resumes it)".replace("  ", " "))
        return 0
    row = board.paused(root)
    print(f"{name} is paused: " + ("its agent was told to land what's in flight; " if row.get("told") else
                                   "it was at work and couldn't be told, so it stops when this turn ends; " if row.get("working") else "")
          + "colony sends it nothing, and what it waits on is off the person's list until it is resumed")
    return 0


def cmd_close(a):
    from . import board
    try:
        out = board.close_project(_project(a.name), cancel=a.cancel)
    except ValueError as e:
        print(e)
        return 1
    print({"kept": f"{a.name} stays on the board",
           "closed": f"{a.name} is closed: nothing was running, so it is off the board now; its files and conversation are kept",
           "closing": f"{a.name} is landing its work; once its turn ends with nothing running it comes off the board, its "
                      "files and conversation kept (colony track reopens it)"}[out])
    return 0


def cmd_nest(a):
    from . import board, nest
    if a.overview:
        name = a.name or nest.nest_of(board.root_of())
        if name not in nest.nests():
            raise SystemExit("Choose an existing nest.")
        from . import lead
        lines, waits = nest.overview(name)
        print("\n".join(lines + nest.wait_lines(waits.values())))
        for member in nest.nests()[name]["members"]:
            print(f"{Path(member).name} · full roadmap · {lead.plan_path(member)}")
        return 0
    if a.lead or a.scope or a.direction or a.finish:
        if not a.name or (a.finish and (a.lead or a.projects)) or not (
                a.finish or (a.lead and a.projects and (a.scope or a.direction))):
            raise SystemExit('colony nest NAME PROJECT... --lead PROJECT (--scope "outcome" | --direction "purpose") or NAME --finish "scope"')
        try:
            changed = nest.leadership(a.name, a.finish or a.scope or a.direction, _project(a.lead) if a.lead else None,
                                      [_project(n) for n in a.projects], direction=bool(a.direction))
        except ValueError as e:
            raise SystemExit(str(e))
        print("Leadership updated." if changed else "Leadership unchanged.")
        return 0
    if a.answers:
        root = board.root_of()
        if not nest.nest_of(root):
            print("This project is in no nest, so it has no nestmates' answers to read.")
            return 0
        since, at = None, board.now()
        if a.since:
            from datetime import datetime, timezone
            try:
                since = datetime.strptime(a.since, "%Y-%m-%d").astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                raise SystemExit("colony nest --answers --since 2026-11-18 (a day, as year-month-day)")
        found = nest.answers(root, since)
        print(nest.render_answers(found) or "The person has answered nothing on your nestmates' boards "
              + (f"since {a.since}." if a.since else "since you last read them (--since 2026-11-18 looks back from a day)."))
        if not a.since:
            nest.read_now(root, at)
        return 0
    if a.rename:
        if not a.name:
            raise SystemExit('colony nest NAME --rename NEW --words "the person\'s words"')
        try:
            done = nest.rename(a.name, a.rename, a.words or "")
        except ValueError as e:
            print(e)
            return 1
        print(f"The {a.name} nest is now {a.rename}; its projects are told" if done else f"It is already called {a.rename}")
        return 0
    if a.vision:
        if not (a.name and a.file):
            raise SystemExit("colony nest NAME --vision --file PATH --words \"the person's words\" --context \"your reading\"")
        try:
            changed = nest.set_vision(a.name, Path(a.file).read_text(), a.words or "", a.context or "")
        except (ValueError, OSError) as e:
            print(e)
            return 1
        print(f"The {a.name} nest's shared vision is {'saved; every member hears the change' if changed else 'unchanged'}")
        return 0
    if a.standard is not None or a.drop:
        if not a.name:
            raise SystemExit('colony nest NAME --standard "the person\'s words" --from PROJECT [--replaces N]')
        try:
            nest.standard(a.name, a.standard or "", a.source or "", a.drop or a.replaces)
        except ValueError as e:
            print(e)
            return 1
        print(f"The {a.name} nest's standards are saved")
        return 0
    if a.register:
        if not a.name:
            raise SystemExit("colony nest NAME --register PATH (the file its flagship keeps of who owns what)")
        try:
            done = nest.set_register(a.name, a.register)
        except ValueError as e:
            print(e)
            return 1
        rows = nest.register(a.name)
        print(f"The {a.name} nest's register is {Path(a.register).expanduser().resolve()}"
              + ("; its members are told" if done else " already")
              + f". {len(rows)} piece(s) with a key in backticks"
              + (f", {sum(1 for r in rows.values() if r['home'])} of them with one member's name at the start of their Home"
                 if rows else ": colony reads a row's key from `key` at the start of its Piece cell") + ".")
        return 0
    if a.flagship is not None:
        if not a.name:
            raise SystemExit("colony nest NAME --flagship PROJECT (default: this project)")
        root = _project(a.flagship) if a.flagship else board.root_of()
        try:
            done = nest.set_flagship(a.name, root)
        except ValueError as e:
            print(e)
            return 1
        print(f"{root.name} is the {a.name} nest's flagship" + ("; it and its nestmates are told" if done else " already"))
        return 0
    roots = [_project(n) for n in a.projects] or ([board.root_of()] if a.name or a.leave else [])
    if a.leave:
        for r in roots:
            left = nest.leave(r)
            print(f"{r.name} left the {left} nest" if left else f"{r.name} is in no nest")
        return 0
    if a.name and not a.projects and a.name in nest.nests():
        # The bare form of a nest that exists is a look at it, its whole vision: it moves nobody (m0bfef4a4).
        n, here = nest.nests()[a.name], roots[0]
        print(f"{a.name}: {', '.join(Path(p).name for p in n.get('members', [])) or '(no projects)'}")
        print((n.get("vision") or "").strip() or "It has no shared vision yet.")
        if str(here.resolve()) not in n.get("members", []):
            print(f"\n{here.name} isn't in it. To put it there: colony nest {shlex.quote(a.name)} {shlex.quote(here.name)}")
        return 0
    if a.name:
        was = nest.nest_of(roots[0]) if not a.projects else None
        if was:                                 # a new nest's name alone never moves this project out of its own
            print(f"{roots[0].name} is in the {was} nest. To move it to {a.name}: colony nest {a.name} {roots[0].name}")
            return 1
        for r in roots:
            print(f"{r.name} is in the {a.name} nest" + ("" if nest.join(r, a.name) else " already"))
        return 0
    data = nest.nests()
    if not data:
        print("No nests yet. colony nest NAME PROJECT... puts projects that share a purpose in one.")
    for name, n in data.items():
        first = (n.get("vision") or "").strip().splitlines()
        print(f"{name}: {', '.join(Path(p).name + (' (flagship)' if p == n.get('flagship') else '') for p in n.get('members', [])) or '(no projects)'}"
              + (f"\n  shared vision: {first[0][:100]}" if first else ""))
        for line in nest.leadership_lines(n):
            print("  " + line)
        for k, row in enumerate(n.get("standards", []), 1):
            print(f"  standard {k}: \"{row['words']}\"" + (f" (said in {row['from']})" if row.get("from") else ""))
    return 0


def cmd_archive(a):
    from . import board
    try:
        out = board.archive_together([_project(a.name)], why=a.why or "")
    except ValueError as e:
        print(e)
        return 1
    for name, state in out.items():
        print(f"{name} is landing the turn it's in; then it comes off the board, its files and conversation kept. "
              "Projects → Archived brings it back, and its agent hears why it was archived."
              if state == "closing" else f"{name} is archived" if state == "closed" else f"{name}: {state}")
    return 0 if all(v in ("closing", "closed") for v in out.values()) else 1


def cmd_delete(a):
    from . import board
    dest = board.delete_project(_project(a.name))
    print(f"{a.name} deleted: its folder is in the trash at {dest}")
    return 0


def cmd_program(a):
    """Move a project's own agent to another program at its next break (R189, by hand for its trial)."""
    from . import context, providers
    root = _project(a.name)
    if a.program not in providers.PROVIDERS:
        raise SystemExit(f"colony program: one of {', '.join(providers.PROVIDERS)}")
    try:
        context.move(root, a.program, person=bool(a.words.strip()))
    except ValueError as err:
        raise SystemExit(f"colony program: {err}" + ("" if a.words.strip() else
                         '\nIf the person asked for this move, their word settles the score: add --words "what they said"'))
    print(f"{root.name} moves to {providers.get(a.program).label} at its next break: its agent writes a carry-over, "
          "then its console starts there and takes up the conversation")
    return 0


def cmd_turbo(a):
    """Each program's pace this week: its use against what's expected by now, turbo on or off, the reset, and what
    turbo is doing for each of its projects. --nothing, from a project's agent answering turbo's note: nothing worth
    doing, so turbo sends it no more until its roadmap changes shape."""
    from . import board, pool, providers, turbo, usage, wakes
    if a.only and not a.all_tiers:
        raise SystemExit("colony turbo: --only needs --all-tiers")
    if a.all_tiers and not a.prefer:
        raise SystemExit("colony turbo: --all-tiers needs --prefer PROGRAM")
    if a.replace_routing and not a.all_tiers:
        raise SystemExit("colony turbo: --replace-routing PROJECT needs --all-tiers with --prefer")
    if a.lean is not None:
        if a.prefer or a.nest or a.until or a.early or a.full or a.nothing or a.reminder_trial:
            raise SystemExit("colony turbo: use --lean PROGRAM or --lean auto on its own")
        try:
            mark = pool.set_lean(a.lean)
        except ValueError as err:
            raise SystemExit(f"colony turbo --lean: {err}")
        print(f"New helpers go to {providers.get(a.lean).label} until {usage.when(mark['resets_at'])} "
              "or its weekly limit." if mark else "New helpers are back on Auto.")
        return 0
    if a.reminder_trial:
        from . import reminders
        if a.prefer or a.nest or a.until or a.early or a.full or a.nothing:
            raise SystemExit("colony turbo: use --reminder-trial on its own")
        try:
            reminders.arm(a.reminder_trial)
        except ValueError as err:
            raise SystemExit(f"colony turbo: {err}")
        print(reminders.report(time.time()) or "Reminder trial off.")
        return 0
    if a.prefer:
        if not a.nest or a.early or a.full or a.nothing:
            raise SystemExit("colony turbo: use --prefer PROGRAM --nest NAME --until TIME, or --prefer off --nest NAME")
        try:
            mark = pool.prefer_nest(a.nest, a.prefer, wakes.moment(a.until) if a.until else None,
                                    all_tiers=a.all_tiers, only=a.only, replace=[_project(n) for n in a.replace_routing], why=a.why)
        except ValueError as err:
            raise SystemExit(f"colony turbo: {err}")
        if mark:
            label = providers.get(a.prefer).label
            scope = "All comparable helper tiers" if a.all_tiers else "Eligible helpers"
            cutoff = "99%, " if a.all_tiers else ""
            action = "can use only" if a.only else "prefer"
            print(f"{scope} in {a.nest} {action} {label} until {cutoff}its reset or {usage.when(mark['until'])}.")
        else:
            print(f"Cleared the temporary provider preference for {a.nest}.")
        return 0
    if a.nest or a.until:
        raise SystemExit("colony turbo: --nest and --until are used with --prefer")
    if a.early:
        if a.early == "off":
            for k in providers.PROVIDERS:
                pool.mark_early(k, False)
            print("no program's week is marked to be used up early")
            return 0
        if a.early not in providers.PROVIDERS:
            raise SystemExit(f"colony turbo --early: one of {', '.join(providers.PROVIDERS)}, or off")
        try:
            pool.mark_early(a.early, full=a.full)
        except ValueError as err:
            raise SystemExit(f"colony turbo --early: {err}")
        print(f"{providers.get(a.early).label}'s week is to be used up now, for the person's reset of it: builds that "
              "can go there go, until a reading shows the reset" + (", to 100%, credits or not" if a.full else ""))
        print(turbo.report())
        return 0
    if a.nothing:
        root = board.root_of()
        if not (root / ".board").is_dir() or root.resolve() not in {p.resolve() for p in board.projects()}:
            raise SystemExit("colony turbo --nothing: run it in a project on the board")
        turbo.nothing(root)
        print(f"noted for {root.name}: nothing more from turbo until its roadmap changes")
        return 0
    print(turbo.report())
    if mark := pool.lean():
        print(f"New helpers prefer {providers.get(mark['program']).label} until {usage.when(mark['resets_at'])} "
              "or its weekly limit.")
    root = board.root_of()
    if (root / ".board").is_dir() and root.resolve() in {p.resolve() for p in board.projects()}:
        from . import pool
        try:
            print(pool.placing(root))            # where this project's next build starts, and why (R183)
        except Exception:
            pass
    return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:3] == ["context", "--hook", "wait"]:
        # before every shell command of every agent: answered before the parser is even built (colony/waiting.py)
        from . import waiting
        return waiting.hook(args[4] if args[3:4] == ["--console"] and len(args) > 4 else None)
    if args[:3] == ["context", "--hook", "resume"]:
        # before every message an agent sends a helper: a large finished one starts its next round fresh (R205)
        from . import compaction
        return compaction.resume_hook(args[4] if args[3:4] == ["--console"] and len(args) > 4 else None, sys.stdin, sys.stdout)
    if args[:1] == ["run"]:
        # a test run on the machine's shared cores (R239): it becomes its command, so nothing else loads first
        from . import cores
        return cores.main(args[1:])
    if args[:2] == ["hand", "--hook"]:
        # before every helper an agent starts: answered before the parser is built (colony/hand.py)
        from . import hand
        return hand.hook(console=args[3] if args[2:3] == ["--console"] and len(args) > 3 else None)
    ap = argparse.ArgumentParser(prog="colony", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("track"); p.add_argument("path", nargs="?", default=".")
    p.add_argument("--name", help="a second project in a folder that has its own, under this name")
    p.add_argument('--role', choices=('lead', 'helper'), help='when adding another agent, switch lead or add a helper')
    for k in ("provider", "model", "effort", "permissions"):
        p.add_argument(f"--{k}", help="for this project (default: the global setting)")
    p.add_argument("--private", action="store_true", help="keep everything of colony's out of the project's git "
                   "history (for a public or shared repository); it stays private at every later wiring")
    p.set_defaults(fn=cmd_track)
    p = sub.add_parser("board"); p.add_argument("--port", type=int)
    p.add_argument("--check-hosted", action="store_true",
                   help="check hosted sign-in isolation once, without changing accounts or blocking startup")
    p.add_argument("--lan", action="store_true", help="also answer every device on your home network (the default is this machine only)")

    p.add_argument("--foreground", action="store_true", help="run here instead of in its tmux session")
    p.add_argument("--local", action="store_true", help="answer only this machine, whatever the settings say")

    p.set_defaults(fn=cmd_board)
    sub.add_parser("restart").set_defaults(fn=cmd_restart)
    p = sub.add_parser("stop"); p.set_defaults(fn=cmd_stop)
    p.add_argument("--still", action="store_true", help="each project lands its work first, and the Codex hosts stop too: for copying colony's folders")
    p.add_argument("--wait", type=float, default=60, help="minutes to wait for work to land (default 60)")
    p = sub.add_parser("resume", help="resume automatic work after checking a restored colony")
    p.add_argument("--restored", action="store_true", required=True, help="this restored copy has been checked")
    p.set_defaults(fn=cmd_resume)
    p = sub.add_parser("move", help="move a project to another folder, landing its work first; everything follows it")
    p.add_argument("name"); p.add_argument("--to", help="where (default ~/Colony/projects/NAME)")
    p.add_argument("--yes", action="store_true", help="move it although something outside it names its folder")
    p.add_argument("--wait", type=float, default=60, help="minutes to wait for its work to land (default 60)")
    p.set_defaults(fn=cmd_move)
    p = sub.add_parser("urls"); p.add_argument("--port", type=int, default=8790); p.set_defaults(fn=cmd_urls)
    p = sub.add_parser("remote", help="the board from your own devices, anywhere, through Tailscale (no one else reaches it)")
    p.add_argument("--off", action="store_true", help="stop: the board is reached as it was before")
    p.add_argument("--check", action="store_true", help="say where Tailscale and the board stand")
    p.add_argument("--port", type=int, default=8790); p.set_defaults(fn=cmd_remote)
    p = sub.add_parser("voice", help="replies read aloud in a natural voice made on this machine (Kokoro)")
    p.add_argument("--setup", action="store_true", help="install it: its own Python and the model, once")
    p.set_defaults(fn=cmd_voice)
    p = sub.add_parser("doctor")
    checks = p.add_mutually_exclusive_group()
    checks.add_argument("--tests", action="store_true", help="also run the test suite")
    checks.add_argument("--hosted", action="store_true", help="only check hosted sign-in isolation, exit 1 if unavailable")
    p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("friction", help="the friction on record in one list, to read for shared causes")
    p.add_argument("--since", help="a date, as 2026-11-01 (two weeks back unless said)")
    p.set_defaults(fn=cmd_friction)
    sub.add_parser("whoami").set_defaults(fn=cmd_whoami)
    p = sub.add_parser('rename', help="change this project's own name on the board, or a second name it goes by")
    p.add_argument('name', nargs='?'); p.add_argument('--why', default='')
    p.add_argument('--also', metavar='NAME', help="add a second name the person calls it: mail to it reaches this project")
    p.add_argument('--not', dest='drop', metavar='NAME', help="take a second name off")
    p.set_defaults(fn=cmd_rename)

    p = sub.add_parser("pair", help="a ChatGPT pairing code for a Codex project (--check CODE confirms it)")
    p.add_argument("name", nargs="?"); p.add_argument("--check", metavar="CODE"); p.set_defaults(fn=cmd_pair)
    p = sub.add_parser("gate", help="a decision for the person, as a card they answer from without reading Chat")
    p.add_argument("question", help="the decision itself, one sentence ending in '?': a yes or no where it can be, "
                   "else the choice and what decides it (with --answered/--withdraw: their words, or why)")
    p.add_argument("--item")
    p.add_argument("--why", default="", help="what brought up the decision and what depends on it. Include a concrete "
                   "example if it helps them answer, or link straight to it with --open")
    p.add_argument("--default", help="what you would take if it were yours: shown with the question for the person to "
                   "take in a tap. It never stands by itself; the gate waits for their answer")
    p.add_argument("--option", action=_InOrder, default=[], help="an answer the person can tap (repeat for each)")
    p.add_argument("--for", dest="speaks_for", action=_InOrder, metavar="TEXT", help="what speaks for the --option before it")
    p.add_argument("--against", action=_InOrder, metavar="TEXT", help="what the --option before it costs or risks")
    p.add_argument("--recommended", help="the option you recommend: shown first, marked, one tap to choose")
    p.add_argument("--because", help="with --recommended: why that one over the others")
    p.add_argument("--open", metavar="LINK", help="what its card opens for the person: a page this project serves now "
                   "(colony serve), never localhost, or a Library link's title, with #PLACE for a place in that page "
                   "(default: the first address in its words)")
    p.add_argument("--reframes", metavar="ID", help="this question replaces gate ID, asked again with what it was missing")
    p.add_argument("--told", help="with --reframes: your answer to the person's question, shown with the decision")
    p.add_argument("--answered", metavar="ID", help="the person answered gate ID in conversation; QUESTION is their answer")
    p.add_argument("--context", help="with --answered: your reading of what they meant")
    p.add_argument("--withdraw", metavar="ID", help="gate ID no longer applies (superseded, moot); QUESTION says why")
    p.add_argument("--when", metavar="ITEM", help="the question waits, off the person's list, until roadmap ITEM starts")
    p.add_argument("--by", metavar="WHEN", help="a deadline the world sets (a filing date, a shop's closing): HH:MM, a "
                   "date, or a date-time (2026-11-13T16:00). It leads the person's Inbox from the day before; nothing "
                   "happens by itself when it passes")
    p.add_argument("--rise", metavar="DURATION", help="with --by: lead their Inbox from this long before the deadline "
                   "(7d, 2h) instead of a day")
    p.add_argument("--from", dest="not_before", metavar="DAY", help="the question can't be acted on before this day: "
                   "off the person's list until then")
    p.add_argument("--consult", metavar="ID", help="the first-round consultation that supplied this gate's points")
    p.add_argument("--points", metavar="FILE", help="JSON list of points with text and consultant numbers (- for stdin)")
    p.add_argument("--accept", action="append", default=[], metavar="POINT", help="with --answered: a point the person accepted, e.g. P1")
    p.add_argument("--reject", action="append", default=[], metavar="POINT", help="with --answered: a point the person rejected, e.g. P2")
    p.set_defaults(fn=cmd_gate)
    sub.add_parser("statusline", help="(Claude Code's status line) record its usage limits").set_defaults(fn=cmd_statusline)
    p = sub.add_parser("hand", help="start, tell or stop a standalone helper")
    one = p.add_mutually_exclusive_group(required=True)
    one.add_argument("--start", metavar="TIER", help="start a helper of TIER (routine, step-up, ...) on the program "
                     "colony picks for it, its brief on stdin, in the folder this runs from. On the lead's program "
                     "it normally recommends a native helper unless you specify --blind")
    one.add_argument("--stop", metavar="JOB", help="stop handed job JOB (its id, h...) and everything it started; its report comes as a note")
    one.add_argument("--tell", nargs=2, metavar=("JOB", "LINE"),
                     help="amend a running hand: it gets the line with its next command, and what it is running carries "
                     "on. For a completed hand, continue from its report and branch")
    p.add_argument("--now", action="store_true", help="with --tell: interrupt it for the line, cutting off what it is running")
    p.add_argument("--worktree", action="store_true", help="with --start: in a worktree of its own")
    p.add_argument("--program", help="with --start: the program the person named for this "
                   "helper, in place of colony's pick (--why: their ask). On the lead's program without --blind, "
                   "reserve one native start per tier. Start it by name before reserving another of that tier.")
    p.add_argument("--needs", metavar="NAME", help="with --start: what only some programs can do, as your session start "
                   "names it (pictures, reddit); the helper goes to one that can, before pace and price")
    p.add_argument("--description", default="", help="with --start: a few words on its task, for its record and report")
    p.add_argument("--blind", action="store_true", help="with --start from an empty scratch folder outside the project, "
                   "run independently on the selected program without project startup instructions or shared notes")
    p.add_argument("--why", default="", help="with --stop: why, for the job's record; with --program: the person's ask")
    p.set_defaults(fn=cmd_hand)
    p = sub.add_parser("job", help="how a helper job turned out, once you've weighed its work: accepted, corrected or redone")
    p.add_argument("id", help="the job's id (from its start or its report), or the start of it; a helper spawned on "
                   "Codex, its task name")
    p.add_argument("outcome", nargs="?", choices=("accepted", "corrected", "redone"),
                   help="how it turned out; leave it out to name only the item it served (--item), for an old job")
    p.add_argument("--by", choices=("builder", "review", "live", "person"), help="who found what needed correcting")
    p.add_argument("--item", help="the roadmap item it served, where its brief didn't say; none for work that served no item")
    p.add_argument("--why", help="a few words on what was corrected or redone")
    p.add_argument("--note", help="what the job plainly showed of its model, strong or weak at a kind of task: handed "
                   "back beside your tiers at each session start")
    p.set_defaults(fn=cmd_job)
    p = sub.add_parser("jobs", help="the helper jobs: what each cost, its time and how it turned out; or one item's whole cost")
    p.add_argument("item", nargs="?"); p.add_argument("--days", type=int, default=7)
    p.add_argument("--trial", action="store_true", help="the risk-tag trial's reading (R192), over its projects")
    p.set_defaults(fn=cmd_jobs)
    p = sub.add_parser("consult", help="two fresh models from different families, at a decision costly to change")
    p.add_argument("decision", help="the roadmap item (R12) or a short name for the decision")
    p.add_argument("question", nargs="?", help="the decision, in a sentence or two")
    p.add_argument("--digest", metavar="FILE", help="your digest of the facts, each with its source (- for stdin)")
    p.add_argument("--plan", metavar="FILE", help="round two: your revised approach, for the consultants to check, given with round one's question and --digest")
    p.add_argument("--adopt", metavar="ID", help="record which points of consultation ID the person accepted (DECISION is their words)")
    p.add_argument("--context", help="with --adopt: your reading of what they meant")
    p.add_argument("--by-agent", metavar="WHY", help="with --adopt: you adopted the points yourself; WHY is what makes the decision yours (a standing rule, their answer)")
    p.add_argument("--show", metavar="ID", help="show consultation ID again")
    p.set_defaults(fn=cmd_consult)

    p = sub.add_parser("room", help="one pass in the research room: a prompt on stdin, searched and read on the "
                                        "web only, its text screened before it is printed")
    p.add_argument("--provider", help="the program to run it on (default: colony's)")
    p.add_argument("--model", help="default: the program's routine tier")
    p.add_argument("--effort")
    p.add_argument("--timeout", type=float, default=1800, help="seconds before it is stopped as hung (default 1800)")
    p.add_argument("--no-screen", action="store_true", help="print its own text, for a caller that screens it itself")
    p.set_defaults(fn=cmd_room)
    p = sub.add_parser("notes"); p.add_argument("item", nargs="?"); p.add_argument("--deliver", action="store_true")
    p.add_argument("--console", metavar="PROVIDER", help="(hook) deliver only in this provider's matching board console")
    p.add_argument("--session", action="store_true"); p.set_defaults(fn=cmd_notes)

    p = sub.add_parser("connect", help="outside services (an API, a mailbox): what's granted here, or --add one")
    p.add_argument("--request", metavar="SERVICE", help="check setup for this project, with --about for what it needs")
    p.add_argument("--add", metavar="NAME"); p.add_argument("--title", default="")
    p.add_argument("--command", help="what starts its MCP server, its version pinned (none: keys for your own script)")
    p.add_argument("--with", dest="with_", metavar="NAME", help="run a command with a keys-only connection's keys: --with NAME -- COMMAND")
    p.add_argument("--remove", metavar="NAME", help="drop a connection added here that the person hasn't approved")
    p.add_argument("--list", action="store_true", help="the connectors that exist, on or off here")
    p.add_argument("--on", metavar="NAME", help="switch a connector on here (the console reloads when idle)")
    p.add_argument("--off", metavar="NAME", help="switch a connector off here")
    p.add_argument("--audit", metavar="NAME", help=argparse.SUPPRESS)
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.add_argument("--key", action="append", default=[], help="a key the person enters in Settings (repeat)")
    p.add_argument("--hold", action="append", default=[], help="a tool that runs only on the person's tap (repeat)")
    p.add_argument("--tool", action="append", default=[], help="offer only these tools (repeat)")
    p.add_argument("--about", default=""); p.add_argument("--service", help="the service it reaches, if not its name (gmail)")
    p.set_defaults(fn=cmd_connect)
    p = sub.add_parser("picture", help="read or complete a project picture request")
    p.add_argument("request")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--file")
    g.add_argument("--unavailable", action="store_true")
    p.set_defaults(fn=cmd_picture)
    p = sub.add_parser("noted"); p.add_argument("id"); p.add_argument("text"); p.set_defaults(fn=cmd_noted)
    p = sub.add_parser("topic-closed", help="record closed or open topics for the next context refresh")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--settled", metavar="TEXT", help="what it settled: what the person and you meant, and whose idea each was")
    g.add_argument("--parked", metavar="TEXT", help="where it waits (an existing item's notes where one fits) and its open question")
    p.add_argument("--open", dest="open_text", metavar="TEXT",
                   help='where each open topic stands and its open question, or "nothing open"')
    p.set_defaults(fn=cmd_topic_closed)
    p = sub.add_parser("history", help="this project's conversation history, by section, each titled in one line (the ledger)")
    p.add_argument("section", nargs="?", help="open one section: its summary and the messages in it")
    p.add_argument("--raw", action="store_true", help="with a section: a page of its prose")
    p.add_argument("--page", type=int, metavar="N", help="with --raw: page number (default: 1)")
    p.add_argument("--search", metavar="WORDS", help="search every section's prose")
    p.add_argument("--item", metavar="R#", help="an item's created, started and finished dates, the sections from its time, its commits")
    p.add_argument("--build", action="store_true", help="bring the ledger up to date now (the watcher does it by itself)")
    p.add_argument("--all", action="store_true", help="list every section (default: recent sections); with --build: every project")
    p.add_argument("--limit", type=int, default=6, help="with --build: titles to write per project")
    p.set_defaults(fn=cmd_history)
    p = sub.add_parser("needs-you", help="this turn asks the person something: it waits on their list when it ends, "
                       "the question its card's last line")
    p.add_argument("question", nargs="?", default="", help="the reason it needs them, one sentence ending in '?': a yes "
                   "or no where it can be, else the choice and what decides it")
    p.set_defaults(fn=cmd_needs_you)
    sub.add_parser("projects").set_defaults(fn=cmd_projects)
    p = sub.add_parser("send"); p.add_argument("to"); p.add_argument("text", help="the message, or - to read it from stdin")
    p.add_argument("--ask", action="store_true", help="it expects an answer")
    p.add_argument("--urgent", action="store_true", help="deliver even mid-turn, not when the turn ends")
    p.add_argument("--dev", action="store_true", help="a report of where colony's shape got in your way: tagged, and "
                   "quiet (it waits for the recipient's next turn or idle mark; past that, it wakes them only if it needs them)")
    p.add_argument("--idea", action="store_true", help="Dev mode: tell Colony about an observed improvement other "
                   "projects could reuse. Goes with its next turn and never starts one.")
    p.add_argument("--next-turn", action="store_true", help="informational only, never start a turn or call a mail reader")
    p.add_argument("--quiet", action="store_true", help="low priority, nothing to act on at once: it waits for the "
                   "recipient's next turn, handed with its prompt, or for 50 minutes of their sitting idle (a turn "
                   "of its own then); reaching them idle longer or asleep, a small model reads it and wakes them "
                   "only if it needs them")
    p.set_defaults(fn=cmd_send)
    p = sub.add_parser("reply"); p.add_argument("id"); p.add_argument("text"); p.set_defaults(fn=cmd_reply)

    p = sub.add_parser("mail"); p.add_argument("--project"); p.add_argument("--last", type=int, default=20)
    p.add_argument("--ideas", action="store_true", help="all incoming Dev ideas still awaiting an answer, regardless of age")
    p.set_defaults(fn=cmd_mail)
    p = sub.add_parser("peek"); p.add_argument("name"); p.add_argument("-n", "--lines", type=int, default=30)
    p.set_defaults(fn=cmd_peek)
    p = sub.add_parser("tell", help="a note to a project, signed as you (not the person's words)")
    p.add_argument("name"); p.add_argument("text"); p.set_defaults(fn=cmd_tell)
    p = sub.add_parser("pin", help="keep a file in the project or a URL in its Library, for the person and you")
    p.add_argument("target"); p.add_argument("--title"); p.add_argument("--why")
    p.add_argument("--group", help="the Library heading it goes under")
    p.add_argument("--top", action="store_true", help="keep it at the top"); p.set_defaults(fn=cmd_pin)
    p = sub.add_parser("run", help="run a test command on cores of the machine's shared pool: it waits until they are free (--cpus N, --short, --status)")
    p.set_defaults(fn=lambda a: 0)                   # answered in main before the parser (colony/cores.py)
    p = sub.add_parser("wake", help="a note to this project at a later time, to check back on something (no sleeping process, no cron)")
    p.add_argument("words", nargs="*", metavar="[NAME] WHY", help="the project (this one by default), then what to check")
    p.add_argument("--at", help="HH:MM (today, or tomorrow once past) or a local date-time, 2026-10-29T09:00")
    p.add_argument("--in", dest="within", metavar="DURATION", help="30m, 2h, 1d: five minutes at the soonest")
    p.add_argument("--every", metavar="DURATION", help="again at this interval; 7d without --at or --in comes with the project's other weekly work")
    p.add_argument("--list", action="store_true"); p.add_argument("--cancel", metavar="ID")
    p.set_defaults(fn=cmd_wake)
    p = sub.add_parser("rule", help="the person's standing rules for this project: kept by colony, back at every session start")
    p.add_argument("text", nargs="?", help="the rule (with --retire: why it no longer holds)")
    p.add_argument("--words", help="the person's own words for it"); p.add_argument("--retire", metavar="ID")
    p.add_argument("--why", help="what led to it: the moment or problem behind their words")
    p.add_argument("--context", help="your reading of what it asks in practice")
    p.add_argument("--given", help="the day they said it, where that was before now (YYYY-MM-DD)")
    p.set_defaults(fn=cmd_rule)
    p = sub.add_parser("lesson", help="lessons keyed to colony's actions: adopt one from evidence; it shows as agents "
                                      "take that action, once in each context window")
    p.add_argument("--adopt", "--propose", dest="propose", nargs=2, metavar=("ACTION", "TEXT"), help="the action it rides on (gate, show, ready, connect, ...) and one sentence")
    p.add_argument("--evidence", help="what happened that taught it, and where (project, note or gate id)")
    p.add_argument("--project", help="only for this project (default: every project)")
    p.add_argument("--retire", "--suspect", dest="retire", metavar="ID", help="retire a lesson the evidence turned against")
    p.add_argument("--why", help="what recurred, or how the person overrode it")
    p.add_argument("--recurred", action="store_true", help="how many adopted lessons the mistake came back despite (a measure)")
    p.set_defaults(fn=cmd_lesson)
    p = sub.add_parser("research", help="the colony's research library: look before researching, add what others may reuse")
    p.add_argument("words", nargs="*", help="what you're looking for (none: the newest)")
    p.add_argument("--add", metavar="FILE", help="keep a report for every project"); p.add_argument("--title")
    p.add_argument("--question", help="the question it answers, in plain words"); p.add_argument("--tag", action="append", default=[])
    p.add_argument("--recheck", type=int, default=90, metavar="DAYS", help="when to look again (default 90)")
    p.add_argument("--show", metavar="ID"); p.set_defaults(fn=cmd_research)
    p = sub.add_parser("hint", help="the plan's shape hints; keep KEY \"why\" settles one until the vision changes")
    p.add_argument("action", nargs="?", choices=("keep",)); p.add_argument("key", nargs="?"); p.add_argument("why", nargs="?")
    p.set_defaults(fn=cmd_hint)
    p = sub.add_parser("regroup", help="organize the Library: an entry under a heading, or --rename a heading")
    p.add_argument("target", help="an entry's id, or with --rename the heading to rename"); p.add_argument("heading")
    p.add_argument("--rename", action="store_true"); p.set_defaults(fn=cmd_regroup)
    p = sub.add_parser("unpin", help="put a Library entry in its archive: its part of the work is done")
    p.add_argument("id"); p.add_argument("--why"); p.set_defaults(fn=cmd_unpin)
    p = sub.add_parser("pins", help="what the Library holds: a long one's headings first, then a heading's entries")
    p.add_argument("heading", nargs="?", help="only what is under this heading")
    p.add_argument("--all", action="store_true", help="every entry, however many")
    p.add_argument("--top", metavar="ID", help="keep an entry at the top"); p.add_argument("--untop", metavar="ID", help="no longer")
    p.set_defaults(fn=cmd_pins)
    _clip_parser(sub)
    p = sub.add_parser("show", help="put a deliverable worth seeing in the project's showcase")
    p.add_argument("title"); p.add_argument("--what", required=True, help="what it is, plainly")
    p.add_argument("--try", dest="try_", help="how to see or try it"); p.add_argument("--link", help="a URL, a file in the project, or its board address")
    p.add_argument("--item", help="the roadmap item it comes from"); p.set_defaults(fn=cmd_show)

    p = sub.add_parser("backup", help="the nightly copy of colony: where it stands (the folder: colony settings backup DIR)")
    p.add_argument("--now", action="store_true", help="make a copy now")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("cloud", help="run a long list of test pieces on Claude's cloud computers, and bring the results back")
    what = p.add_subparsers(dest="what", required=True)
    g = what.add_parser("run", help="send one clean copy of a commit, run every piece, end when all results are here (0: all "
                        "passed, 1: some failed, 2: stopped, 3: results missing)")
    g.add_argument("--tree", required=True, help="the repository to test; only what is committed goes")
    g.add_argument("--commit", help="the commit to test (default: the tree's own)")
    g.add_argument("--setup", required=True, metavar="FILE", help="a bash script run once in the tree on each computer, as an "
                   "ordinary user")
    g.add_argument("--pieces", required=True, metavar="FILE", help="one piece a line: NAME, expected seconds (or nothing), "
                   "shell command, with tabs between; it passes on exit 0; $TMPDIR is its own")
    g.add_argument("--machines", type=int, default=4, help="how many cloud computers (default 4; each has 4 cores, 16 GB)")
    g.add_argument("--at-once", type=int, default=4, help="pieces at once on each (default 4)")
    g.add_argument("--limit", type=float, default=5400, metavar="SECONDS", help="the longest a piece may take (default 5400)")
    g.add_argument("--leave", nargs="+", action="extend", default=[], metavar="PATH", help="what stays here: a file or folder in the tree")
    g.add_argument("--allow", nargs="+", action="extend", default=[], metavar="FILE", help="a file whose keys are made up")
    g.add_argument("--history", nargs="+", action="extend", default=[], metavar="REV",
                   help="send these commits and the tested commit with whole trees, names, emails and messages, without parents or tags")
    g.add_argument("--user", metavar="NAME", help="the ordinary user there (default: your user name here)")
    g.add_argument("--out", required=True, metavar="DIR", help="a new folder for the results")
    g.add_argument("--label", default="", help="what the run is")
    g = what.add_parser("read", help="go on reading a run that was interrupted here")
    g.add_argument("out", metavar="DIR")
    p.set_defaults(fn=cmd_cloud)
    p = sub.add_parser("migrate", help="carry colony to a fresh install: what it takes, packed in one archive, and back "
                       "in place there as if it had just restarted")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--into-colony", action="store_true", help="change a still colony to the ~/Colony layout")
    g.add_argument("--list", action="store_true", help="what a pack takes, with sizes, and what it leaves out")
    g.add_argument("--pack", metavar="DIR", help="pack it all into one archive in DIR (another disk)")
    g.add_argument("--unpack", metavar="ARCHIVE", help="on the new machine: everything back in place, then what "
                   "belongs to the machine made again")
    p.add_argument("--force", action="store_true", help="unpack over a colony already here")
    p.set_defaults(fn=cmd_migrate)
    p = sub.add_parser("bench", help="benchmark cards for the models the board can run")
    p.add_argument("what", nargs="?", choices=("card", "import", "pending", "discover", "fetch", "key")); p.add_argument("arg", nargs="?")
    p.set_defaults(fn=cmd_bench)
    p = sub.add_parser("models", help="this project's helper tiers: routine, step-up, chores, rote")
    p.add_argument("what", nargs="?", choices=("set", "reset")); p.add_argument("args", nargs="*"); p.add_argument("--why")
    p.set_defaults(fn=cmd_models)
    p = sub.add_parser('lead', help='shared project lead and canonical plan')
    p.add_argument('--project'); p.add_argument('--pair'); p.add_argument('--switch'); p.add_argument('--words')
    p.add_argument('--fold', metavar='NAME', help="fold the project's other agent NAME back into it: one agent per project")
    p.add_argument('--commit-plan'); p.add_argument('--tested'); p.add_argument('--checks'); p.add_argument('--deployed', action='store_true')
    p.set_defaults(fn=cmd_lead)
    p = sub.add_parser('item', help='scoped item ownership, engagement sync and completing-agent integration')
    p.add_argument('item'); p.add_argument('--owner'); p.add_argument('--start', action='store_true')
    p.add_argument('--sync', action='store_true'); p.add_argument('--handback', action='store_true')
    p.add_argument('--integrate', metavar='TEST_COMMAND'); p.add_argument('--deploy', metavar='COMMAND'); p.add_argument('--push', action='store_true')
    p.set_defaults(fn=cmd_item)
    p = sub.add_parser('progress', help="a completed version: the person's review where an item in it is theirs to try")
    p.add_argument('--define', metavar='MILESTONE', help='plan a checkpoint of whole roadmap items. '
                   'Split out later work before starting the checkpoint.')
    p.add_argument('--outcome')
    p.add_argument('--done', help='describe success. Every included item must still reach [x] or [?] before --ready.')
    p.add_argument('--items', help="with --define, the version's items (R1,R2); naming the items of the version under way "
                   "and more of its milestone, with --words, adds those: approved means unfinished, in that milestone "
                   "and not on hold")
    p.add_argument('--check', help="with --define, what the person does to look at it, in plain words (open it, try one "
                   "thing): their card shows it as For you to look at. Not your own tests: those go in --checks")
    p.add_argument('--mode', choices=('approval', 'check-in'),
                   help="with --define, a label kept with the version; it changes nothing about who settles it: "
                   "your own checks do, unless an item is at [?] or the person sent the version back (then --ready --ask)")
    p.add_argument('--words', help="with --define, the person's own words for it; with --define naming the milestone of "
                   "the version under way, paused, they restate what done means for it in place (its items stay as they "
                   "are); with --items naming its items and more approved ones of its milestone, paused or not, they add "
                   "those to it, what done means staying unless --outcome and --done restate it")
    p.add_argument('--freeze', metavar='DIR', help='copy named static app files from --commit and print a build ID for --ready')
    p.add_argument('--include', action='append', default=[], metavar='FILE', help='repeat for index.html and each asset under DIR')
    p.add_argument('--start'); p.add_argument('--ready', metavar='ARTIFACT_OR_URL'); p.add_argument('--commit'); p.add_argument('--checks')
    p.add_argument('--ask', help="with --ready, where the version waits on the person: what their Approve answers, one "
                   "sentence ending in '?' (R199)")
    p.add_argument('--version', metavar='ID', help="with --ready, a version set aside in review, presented again (its "
                   "lead is told when one leaves the person's Inbox)")
    p.add_argument('--deployed', action='store_true'); p.add_argument('--approve', metavar='CANDIDATE'); p.add_argument('--changes', metavar='CANDIDATE', help='send a version back; one the person approved by mistake too')
    p.add_argument('--next'); p.add_argument('--text'); p.add_argument('--pause', action='store_true'); p.add_argument('--resume', action='store_true')
    p.add_argument('--adopt-goal', action='store_true'); p.add_argument('--clear-goal', action='store_true'); p.set_defaults(fn=cmd_progress)
    p = sub.add_parser("context", help="context refresh status")
    p.add_argument("--hook", choices=["before", "restore", "resume"])
    p.add_argument("--console", choices=["claude", "codex"])
    p.set_defaults(fn=cmd_context)
    p = sub.add_parser("turn", help="(hook) a turn ended; record it if it asks the person something")
    p.add_argument("--console", metavar="PROVIDER", help="(hook) record only in this provider's matching board console")
    p.set_defaults(fn=cmd_turn)
    p = sub.add_parser("choose"); p.add_argument("name"); p.add_argument("option"); p.set_defaults(fn=cmd_choose)
    p = sub.add_parser("new"); p.add_argument("name"); p.add_argument("--in", dest="within")
    for k in ("provider", "model", "effort", "permissions"):
        p.add_argument(f"--{k}", help="for this project (default: the global setting)")
    p.add_argument("--nest", help="put it in this nest (a new name starts one)")
    p.add_argument("--flagship", action="store_true", help="with --nest: it leads the nest, holding its whole with the person")
    p.set_defaults(fn=cmd_new)
    p = sub.add_parser("settings"); p.add_argument("key", nargs="?"); p.add_argument("value", nargs="?")
    p.add_argument("--project", help="a project's own settings instead of the global ones")
    p.set_defaults(fn=cmd_settings)

    p = sub.add_parser("scratch", help="keep scratch beyond its usual 24 hours untouched")
    lease = p.add_mutually_exclusive_group(required=True)
    lease.add_argument("--keep", metavar="PATH", help="start or renew this project's lease")
    lease.add_argument("--list", action="store_true", help="show active scratch leases")
    lease.add_argument("--release", metavar="PATH", help="end this project's lease")
    lease.add_argument("--clear", metavar="PATH", nargs="+", help="delete scratch of this project's that it no longer needs")
    p.add_argument("--for", dest="duration", help="lease duration, up to 14 days (for example 3d)")
    p.add_argument("--why", help="what the project needs to keep the scratch for")
    p.set_defaults(fn=cmd_scratch)

    p = sub.add_parser('vision', help='read the vision or record a clearly agreed conversation change')
    p.add_argument('--file', help='new vision text (- reads stdin)')
    p.add_argument('--words', help='the person’s words agreeing the change; required with --file')
    p.add_argument('--context', help='your reading: what was discussed, what they meant, what it changes; required with --file')
    p.add_argument('--history', action='store_true'); p.set_defaults(fn=cmd_vision)
    p = sub.add_parser("ready", help="tell the person, plainly, what's ready for their OK and how to check it (the card "
                       "follows the item's [?] mark: set it to [~] or [x] to take the card back off their list)")
    p.add_argument("item"); p.add_argument("what")
    p.add_argument("--check", help="a few things to try, in order, each with what they should see")
    p.add_argument("--ask", default="", help="what their Approve answers, one sentence ending in '?' (R199): the card's "
                   "last line, and the approval carries it back to you")
    p.add_argument("--open", metavar="LINK", help="the very page to judge: an address this project serves now (colony "
                   "serve), never localhost, or a Library link's title; where it serves several companies, samples or "
                   "accounts, one that lands on the one that shows it (default: the first address in its words, else "
                   "the project's live site)")
    p.set_defaults(fn=cmd_ready)
    p = sub.add_parser("remove", help="take a project off the board (its files stay)"); p.add_argument("name"); p.set_defaults(fn=cmd_remove)
    p = sub.add_parser("serve", help="serve a project's own local port over https, through Tailscale; keep only the "
                       "apps the person still uses (one served for a try comes off when the try is settled)")
    p.add_argument("port", nargs="?", type=int, help="the local port it listens on (127.0.0.1)")
    p.add_argument("--off", action="store_true", help="stop serving it (with PORT, that port only; alone, all the project serves)")
    p.add_argument("--start", metavar="COMMAND", help="the command that starts what listens on PORT, run from the project's folder "
                   "when a link to it is tapped and nothing answers ('' forgets it)")
    p.add_argument("--name", help="what the person's Apps sheet calls this app (default: the project's name; '' forgets it): "
                   "what it is for, in their words, in 12 characters or fewer, which is what its tile shows; "
                   "the person may rename it there for their own eyes")
    p.add_argument("--path", help="the page its Apps tile opens, where not its root: /_stories ('' forgets it)")
    p.add_argument("--project", help="the project (default: the one this runs in)")
    p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("reboot", help="restart the machine once every project has parked its work (an hour at most)")
    p.add_argument("--off", action="store_true", help="shut it down instead")
    p.add_argument("--within", type=int, default=60, help="minutes the projects have to park (default 60)")
    p.add_argument("--cancel", action="store_true", help="stop it: each project asked carries on")
    p.add_argument("--status", action="store_true", help="how far the parking is")
    p.set_defaults(fn=cmd_reboot)
    p = sub.add_parser("pause", help="pause a project: it lands its work, colony sends it nothing, and what it waits on leaves the person's list until resumed")
    p.add_argument("name", nargs="?"); p.add_argument("--off", action="store_true", help="resume it: what it holds comes back, then its agent")
    p.add_argument("--why", help="what it's for: an agent's resume tells the project's agent this, and that the person didn't resume it")
    p.set_defaults(fn=cmd_pause)
    p = sub.add_parser("close", help="close a project safely: it lands its work, then comes off the board (files and conversation kept)")
    p.add_argument("name"); p.add_argument("--cancel", action="store_true", help="keep it on the board after all")
    p.set_defaults(fn=cmd_close)
    p = sub.add_parser("archive", help="archive a project: its agent packages where it stands, then it comes off the board")
    p.add_argument("name"); p.add_argument("--why", help="why, in the person's words: its agent reads it if it reopens")
    p.set_defaults(fn=cmd_archive)
    p = sub.add_parser("nest", help="nests: projects that share a purpose, and the shared vision they serve")
    p.add_argument("name", nargs="?"); p.add_argument("projects", nargs="*", help="projects to put in it (default: this one)")
    p.add_argument("--leave", action="store_true", help="take the projects (default: this one) out of their nest")
    p.add_argument("--rename", metavar="NEW", help="give the nest NAME a new name, as the person asked (--words their words)")
    p.add_argument("--vision", action="store_true", help="set the nest's shared vision, agreed with the person")
    p.add_argument("--file"); p.add_argument("--words"); p.add_argument("--context")
    p.add_argument("--standard", help="a standard the person stated, in their words, for this nest")
    p.add_argument("--from", dest="source", help="the project they said it in")
    p.add_argument("--replaces", type=int, help="the number of the older standard it replaces")
    p.add_argument("--drop", type=int, help="remove a standard by its number")
    p.add_argument("--answers", action="store_true", help="what the person answered on your nestmates' boards since you "
                   "last read them: their answers to questions and verdicts on items (marks them read)")
    p.add_argument("--since", metavar="DAY", help="with --answers: look back from a day (2026-11-18); marks nothing read")
    p.add_argument("--flagship", nargs="?", const="", metavar="PROJECT", help="make a member (default: this project) the "
                   "nest's flagship, which holds its whole with the person; one per nest")
    p.add_argument("--lead", metavar="PROJECT", help="member entrusted to lead the named projects")
    assignment = p.add_mutually_exclusive_group()
    assignment.add_argument("--direction", action="append", help="guide vision and priorities within this approved purpose until withdrawn")
    assignment.add_argument("--scope", action="append", help="coordinate shared priorities until this outcome is delivered")
    assignment.add_argument("--finish", action="append", help="end leadership of this outcome or purpose")
    p.add_argument("--overview", action="store_true", help="show progress and shared waits from existing records")
    p.add_argument("--register", metavar="PATH", help="the nest's register of who owns what, a Markdown file its flagship "
                   "keeps: each row's Piece cell starts with its key in backticks, its Home cell with the member that owns it")
    p.set_defaults(fn=cmd_nest)
    p = sub.add_parser("delete", help="delete a project: its folder moves to colony's trash"); p.add_argument("name"); p.set_defaults(fn=cmd_delete)

    p = sub.add_parser("program", help="move a project's own agent to another program at its next break (R189)")
    p.add_argument("name"); p.add_argument("program")
    p.add_argument("--words", default="", help="the person asked for this move: what they said (a lower-scoring main model is then no bar)")
    p.set_defaults(fn=cmd_program)
    p = sub.add_parser("turbo", help="each program's pace this week, and what turbo is doing about it")
    p.add_argument("--reminder-trial", metavar="PROGRAM",
                   help="check idle leads with empty queues once in this program's final day (off ends the trial)")
    p.add_argument("--nothing", action="store_true",
                   help="(a project's agent) nothing worth doing: no more from turbo until the roadmap changes")
    p.add_argument("--lean", metavar="PROGRAM|auto", help="prefer a program for new helpers until its reset or limit")
    p.add_argument("--early", metavar="PROGRAM",
                   help="the person resets this program's week as soon as it is used up: use it up now (off: no mark)")
    p.add_argument("--full", action="store_true",
                   help="with --early: to 100%%, where a program past its limit would run on credits; the person resets "
                        "it right there and takes what crosses")
    p.add_argument("--prefer", metavar="PROGRAM", help="temporarily prefer a program in one nest (off clears it)")
    p.add_argument("--all-tiers", action="store_true", help="include rote and paired reviews, ending at 99%% at latest")
    p.add_argument("--only", action="store_true", help="with --all-tiers, block new helpers on other programs")
    p.add_argument("--replace-routing", metavar="PROJECT", action="append", default=[],
                   help="only with the person's explicit permission: temporarily supersede this project's existing "
                        "helper pins and project week limit for these workers")
    p.add_argument("--why", default="", help="the person's authorization for --replace-routing")
    p.add_argument("--nest", help="the nest covered by --prefer")
    p.add_argument("--until", help="when the preference expires, as a local date-time or HH:MM")
    p.set_defaults(fn=cmd_turbo)
    argv = sys.argv[1:] if argv is None else list(argv)
    a, extra = ap.parse_known_args(argv)
    if extra and a.cmd == "wake" and not any(x.startswith("-") for x in extra):
        a.words += extra                             # colony wake NAME --in 2h "why": its words either side of the options
    elif extra:
        a = ap.parse_args(argv)                      # says what it doesn't know, as ever
    code = a.fn(a)
    if a.cmd in ("gate", "show", "ready", "connect", "consult", "vision", "send", "reply", "pin", "research",
                 "needs-you", "progress", "nest", "noted") and not code:
        try:                                            # what the person adopted for this action, as it is taken
            from . import board, lessons
            said = lessons.remind(a.cmd, board.root_of())
            if said:
                print("\n" + said, end="")
        except Exception:
            pass                                        # a lesson never stands in the way of the action itself
    return code

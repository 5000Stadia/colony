"""PROVIDER: Codex app servers for projects, shared by the console and ChatGPT.

Only launch() changes lifecycle. Rendering commands, fingerprints and settings
does not start a daemon. SIGHUP drains admitted turns and never forces shutdown.
"""
import argparse
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import time

from . import context
from .codex_rpc import Client, RPCError
from .codex_transfer import TransferError, atomic_json, transfer
from .jsonfiles import read_json


class RemoteError(RuntimeError):
    pass


_processes = {}                    # reap daemons started by this process after a graceful drain
TESTED_VERSIONS = ('0.159.3', '0.160.0', '0.163.0')
UNTESTED = 'Remote integration requires a tested Codex version on Linux: '


def supported_version(version):
    if any(re.search(r'\b' + re.escape(v) + r'\b', version or '') for v in TESTED_VERSIONS):
        return True
    number = release(version)
    return bool(number) and checked().get(number, {}).get('passed') is True


def release(version):
    found = re.search(r'\d+\.\d+\.\d+', version or '')
    return found.group(0) if found else None


def checked():
    """Codex versions colony has checked for app access on this machine, {version: {at, passed, detail}}."""
    from . import board
    return read_json(board.home() / 'codex-checked.json')


# Run with the new version admitted for the run, so the native checks don't skip it, leaving out the conversation
# transfer: it refuses a schema it hasn't seen, by design, and keeps that conversation local, so it never blocks.
# Colony's own tree failing to load (Dec 11: a check ran while board.py was mid-merge) exits LOADING, and is not
# recorded against the Codex: a failure kept is never rerun, and it held every Codex console local.
LOADING = 3
# The version is admitted before the tests load: their skip is decided as they load.
CHECK = ("import sys, unittest, traceback\n"
         "try:\n from colony import codex_remote as r; r.TESTED_VERSIONS += (sys.argv[1],); "
         "from tests import test_codex_remote as t\n"
         "except BaseException:\n traceback.print_exc(); sys.exit(3)\n"
         "cases = unittest.defaultTestLoader.loadTestsFromTestCase(t.NativeRemoteTest); "
         "suite = unittest.TestSuite(c for c in cases if 'transfer' not in c.id()); "
         "result = unittest.TextTestRunner(verbosity=0).run(suite); "
         "sys.exit(0 if result.wasSuccessful() and result.testsRun and not result.skipped else 1)")


def check_version(version=None):
    """A Codex colony hasn't checked: run colony's native remote checks on it (a local fixture stands in for the
    model, so no tokens), once per version, and admit it for app access if they pass. Returns the record, or None
    when there's nothing to check or another check is running."""
    import fcntl
    from . import board, providers
    version = version if version is not None else providers.get('codex').version()
    number = release(version)
    tests = Path(__file__).resolve().parent.parent / 'tests' / 'test_codex_remote.py'
    if not number or supported_version(version) or number in checked() or not tests.exists() or held():
        return None
    board.home().mkdir(parents=True, exist_ok=True)
    with (board.home() / 'codex-check.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        if number in checked() or held():
            return None
        process = subprocess.Popen([sys.executable, '-c', CHECK, number], cwd=tests.parent.parent, text=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _record_check('check', process.pid)
        try:
            out, err = process.communicate(timeout=1800)
            if process.returncode < 0 or process.returncode == LOADING:
                return None                 # stopped (colony stop --still), or colony itself didn't load: checked again
            passed, detail = process.returncode == 0, (err or out)[-600:]
        except subprocess.TimeoutExpired:
            _stop_tree(process.pid, process_start(process.pid))
            process.communicate()
            passed, detail = False, 'the checks did not finish in 30 minutes'
        finally:
            _record_check('check', None)
        record = dict(at=board.now(), passed=passed, detail=detail)
        atomic_json(board.home() / 'codex-checked.json', dict(checked(), **{number: record}))
        return record


def held():
    """Colony is still, being stilled, or a restored copy waiting for the person's check: no check starts then."""
    from . import board, handover
    return board.restore_held() or handover.stilled()


def _check_path():
    from . import board
    return board.home() / 'codex-check.json'


def _record_check(role, pid):
    """What a check runs, kept by its process (the detached starter, the checks themselves) so a still stop can end
    it with all it started: it runs Codex app hosts of its own, in sessions of their own, that no project home names."""
    with suppress(OSError):
        rows = read_json(_check_path())
        if pid is None:
            rows.pop(role, None)
        else:
            rows[role] = dict(pid=pid, start=process_start(pid))
        atomic_json(_check_path(), rows)


def _stop_tree(pid, start, timeout=15):
    """End a process and everything under it (by parent links, which a new session keeps); returns those left."""
    from . import console
    if not start or process_start(pid) != start:
        return []
    tree = {p: process_start(p) for p in console._descendants(pid)}
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p, began in tree.items():
            if began and process_start(p) == began:
                with suppress(OSError):
                    os.kill(p, sig)
        deadline = time.time() + timeout
        while time.time() < deadline and any(b and process_start(p) == b for p, b in tree.items()):
            time.sleep(0.1)
    return [p for p, b in tree.items() if b and process_start(p) == b]


def stop_check():
    """End a running check of a new Codex and what it started; returns the processes that didn't stop."""
    left = []
    for row in read_json(_check_path()).values():
        if isinstance(row, dict) and row.get('pid'):
            left += _stop_tree(int(row['pid']), row.get('start'))
    if not left:
        _check_path().unlink(missing_ok=True)
    return left


def repair_wanted():
    """The person has the installation's repair connection on Codex: it needs a Codex colony has checked."""
    from . import board
    return board.registry()['settings'].get('repair_provider') == 'codex'


def check_wanted(remote=None):
    """Whether anything here needs app access, so a check of a new Codex is worth running: the project being
    launched has remote on (remote given), any Codex project does (remote None), or the repair connection is on
    Codex. With every project's remote off and repair access elsewhere, nothing runs Codex's remote checks."""
    if remote or repair_wanted():
        return True
    if remote is not None:
        return False
    from . import board, providers
    with suppress(Exception):
        return any(providers.key(providers.of(p)) == 'codex' and board.project_settings(p)[0].get('remote', True)
                   for p in board.projects(adopt=False))
    return False


def needs_check(version):
    """An installed Codex release on Linux that colony has neither listed as tested nor checked yet."""
    number = release(version)
    return (sys.platform.startswith('linux') and bool(number) and not supported_version(version)
            and number not in checked())


def checking():
    """A check of a new Codex is running now (its starter or the checks themselves)."""
    return any(isinstance(row, dict) and row.get('pid') and row.get('start')
               and process_start(int(row['pid'])) == row['start'] for row in read_json(_check_path()).values())


def start_check():
    """check_version in the background, detached, so a console starting meanwhile isn't held up: it comes up local,
    and reloads onto app access at its next idle moment once the check passes (Codex.stale). Not while colony is
    still or waiting for the person's check, nor while one already runs."""
    from . import providers
    if held() or checking():
        return
    process = subprocess.Popen(providers.own_module('colony.codex_remote') + ['check'], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    _record_check('detached', process.pid)


def home_for(root):
    from . import board
    key = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:12]
    return board.codex_homes() / key


def workdir(root):
    from . import board
    return board.workdir(root)


def label(root):
    return Path(root).name


def socket_for(home):
    return Path(home) / 'app-server-control' / 'app-server-control.sock'


def process_start(pid):
    try:
        # Linux start time also protects against signalling a recycled PID.
        fields = Path(f'/proc/{int(pid)}/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19] if fields[0] != 'Z' else None
    except (OSError, ValueError, IndexError):
        return None


def alive(home):
    record = read_json(Path(home) / 'colony-daemon.json')
    process = _processes.get(record.get('pid'))
    if process is not None and process.poll() is not None:
        _processes.pop(record['pid'], None)
        return False
    return bool(record.get('pid') and record.get('start') and process_start(record['pid']) == record['start'])


def status(root):
    home = home_for(root)
    state = read_json(home / 'colony-status.json')
    return dict(state, running=alive(home), home=str(home))


def statuses():
    from . import board
    result = []
    for home in sorted(board.codex_homes().glob('*')):
        if not home.is_dir():
            continue
        value = dict(read_json(home / 'colony-status.json'), running=alive(home), home=str(home))
        value.setdefault('project', read_json(home / 'colony-daemon.json').get('project', str(home)))
        if value['running'] and value.get('mode') != 'pending':
            try:
                with Client(socket_for(home), timeout=1) as client:
                    remote = client.call('remoteControl/status/read')
                value['mode'] = remote['status']
            except (OSError, RPCError):
                value['mode'] = 'unreachable'
        result.append(value)
    return result


def report(home, root, mode, reason='', **extra):
    atomic_json(Path(home) / 'colony-status.json', dict(project=str(root), mode=mode, reason=reason,
                                                      at=time.time(), **extra))


def remote_problem(root, settings):
    """What keeps a project set to app access off it, for colony doctor: the installed Codex untested (it would fall
    back to local at its next start), or its console already running local for a reason. None when nothing does."""
    from . import providers
    if not settings.get('remote', True):
        return None
    version = providers.get('codex').version() or ''
    if not supported_version(version):
        failed = checked().get(release(version) or '', {})
        if failed:
            return (f'{version.strip()} failed colony\'s app-access checks on {failed["at"][:10]}, so its consoles run '
                    f'local; python3 -m unittest tests.test_codex_remote shows why: {failed["detail"][-200:]}')
        return (f'{version.strip() or "this Codex"} is not yet checked for app access, so its consoles run local '
                f'until it is; colony checks it by itself (python3 -m colony.codex_remote check runs it now)')
    from . import console
    status = read_json(home_for(root) / 'colony-status.json') if console.running(context.seat(root)) else {}
    # A previous fallback may have drained its daemon after recording pending.
    local_fallback = status.get('mode') == 'local' or status.get('mode') == 'pending' and not alive(home_for(root))
    if local_fallback and status.get('reason'):
        return f'its console runs local ({status["reason"]}): it reaches the app again at its next start'
    return None


def pair(root, manual_code=None):
    """Pair the existing project host; never start, stop or reconfigure it.

    Only the human-readable code leaves this function. Nothing is persisted or
    logged by Colony; checking a code never creates a replacement.
    """
    home = home_for(root)
    if not alive(home):
        raise RemoteError('Open this project’s console with Remote Control on, then return here to pair it.')
    try:
        with Client(socket_for(home), timeout=40) as client:
            if manual_code is not None:
                if not isinstance(manual_code, str) or not manual_code or len(manual_code) > 256:
                    raise RemoteError('The pairing code is missing or invalid. Request a fresh code.')
                result = client.call('remoteControl/pairing/status', {'manualPairingCode': manual_code})
                return {'claimed': result.get('claimed') is True}
            result = client.call('remoteControl/pairing/start', {'manualCode': True})
            code, expiry = result.get('manualPairingCode'), result.get('expiresAt')
            if not isinstance(code, str) or not code or not isinstance(expiry, int) or expiry <= time.time():
                raise RemoteError('Codex did not return a usable pairing code. Request a fresh code.')
            return {'manualPairingCode': code, 'expiresAt': expiry}
    except (OSError, RPCError):
        # Native errors can include upstream response bodies; keep those out of
        # the board and its logs, particularly during a pairing request.
        raise RemoteError('Could not reach Codex pairing. Check its sign-in and Remote Control connection, then try again.') from None


def paired(root):
    """Whether a ChatGPT app is paired with this project's server, asked of Codex itself when it is running; else
    as last recorded."""
    home = home_for(root)
    if alive(home):
        try:
            with Client(socket_for(home), timeout=2) as client:
                env = client.call('remoteControl/status/read').get('environmentId')
                if env:
                    found = bool(client.call('remoteControl/client/list', {'environmentId': env}).get('data'))
                    if found:
                        pairing_choice(root, 'paired')
                    return found
        except (OSError, RPCError, KeyError):
            pass
    return pairing_choice(root) == 'paired'


def pairing_choice(root, choice=None):
    """Remember the offer/answer, never its short-lived code."""
    path = home_for(root) / 'colony-pairing.json'
    if choice is not None:
        atomic_json(path, {'choice': choice, 'at': time.time()})
    return read_json(path).get('choice')


def offer_pairing(root):
    """A project's first remote connection: its own agent asks the person whether to connect it to ChatGPT and, on
    yes, hands them a fresh code.

    launch() holds the project lock. A reconnect must not repeat the offer.
    """
    from . import board
    if pairing_choice(root) is not None:
        return
    name = Path(root).name
    ask = (f"Ask the person whether to connect {name} to ChatGPT now. On yes, run `colony pair {name}` and give them "
           "the code it prints in your reply, with its steps: in the ChatGPT app, signed in to the same account, open "
           f"Codex → Add manually and enter it before it expires. Then confirm with `colony pair {name} --check CODE`. "
           "A code goes only in your reply, never in a note or message; on Not now, leave it, as the project page "
           "keeps a Connect button.")
    board.add_note(Path(root), None, ask.replace(f"connect {name}", "connect this project"), author="colony")
    pairing_choice(root, 'offered')


def environment(root, home, source):
    from . import board, console
    env = {k: v for k, v in os.environ.items() if not k.startswith('COLONY_')}
    env.update(CODEX_HOME=str(home), COLONY_CODEX_SOURCE_HOME=str(source),
               COLONY_PROJECT=str(Path(root).resolve()), COLONY_CONSOLE=context.seat(root),
               COLONY_BOARD_HOME=str(board.home()), COLONY_SECRETS_HOME=str(board.secrets()))
    # Remote enrollment uses the person's ChatGPT sign-in, not an unrelated API key.
    env.pop('OPENAI_API_KEY', None)
    env.pop('CODEX_API_KEY', None)
    return env


def toml(value):
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + '=' + toml(v) for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(toml(v) for v in value) + ']'
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return json.dumps(value, ensure_ascii=False)


def user_config(source):
    import tomllib
    path = Path(source) / 'config.toml'
    return tomllib.loads(path.read_text()) if path.exists() else {}


def prepare_home(root, home, source):
    """Keep credentials shared; do not clone refresh tokens into multiple homes."""
    config = user_config(source)
    if config.get('cli_auth_credentials_store', 'file') not in ('file', 'auto') or not (source / 'auth.json').is_file():
        raise RemoteError('ChatGPT file sign-in is needed for a project remote host; sign in with Codex first')
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    for name in ('auth.json', 'skills', 'plugins', 'rules', 'agents', 'AGENTS.md', 'AGENTS.override.md'):
        origin, target = source / name, home / name
        if origin.exists():
            if target.is_symlink():
                if target.resolve() != origin.resolve():
                    raise RemoteError('Owned Codex home has an unexpected shared-file target')
            elif target.exists():
                raise RemoteError('Owned Codex home contains an independent sign-in or shared configuration')
            else:
                target.symlink_to(origin, target_is_directory=origin.is_dir())
    # Catalogs are writable caches, unlike shared credentials/configuration. Different CLI
    # versions may advertise different models; a host must not overwrite another's cache.
    origin, target = source / 'models_cache.json', home / 'models_cache.json'
    if target.is_symlink():
        if target.resolve() != origin.resolve():
            raise RemoteError('Owned Codex home has an unexpected catalog target')
        target.unlink()
    if not target.exists() and origin.is_file():
        target.write_bytes(origin.read_bytes())
    config['cli_auth_credentials_store'] = 'file'
    config['sqlite_home'] = str(home)
    # Paths in a user config are normally relative to the original config directory.
    def absolute_paths(value):
        if isinstance(value, dict):
            return {k: str(source / v) if k in ('config_file', 'model_instructions_file', 'model_catalog_json')
                    and isinstance(v, str) and not Path(v).is_absolute() else absolute_paths(v) for k, v in value.items()}
        if isinstance(value, list):
            return [absolute_paths(v) for v in value]
        return value
    config = absolute_paths(config)
    prior = user_config(home)
    trust = prior.get('hooks', {}).get('state')
    if trust:
        config.setdefault('hooks', {}).setdefault('state', {}).update(trust)
    # A folder trusted here stays trusted through the rebuild; with the person's trust setting on, the project's own
    # folder is trusted before Codex can ask (Dec 14: each rebuild dropped it, and Codex 0.177's reworded question
    # then reached the person).
    folders = dict(config.get('projects') or {})
    for place, entry in (prior.get('projects') or {}).items():
        if isinstance(entry, dict) and entry.get('trust_level') == 'trusted':
            folders.setdefault(place, entry)
    from . import board
    if board.registry()['settings']['trust']:
        folders[str(Path(board.workdir(root)).resolve())] = {'trust_level': 'trusted'}
    if folders:
        config['projects'] = folders
    text = '\n'.join(json.dumps(k) + '=' + toml(v) for k, v in config.items()) + '\n'
    path = home / 'config.toml'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as file:
        file.write(text)


def overrides(root, home, settings, *, tiers=None):
    from . import board, bench, providers
    provider = providers.get('codex')
    config = {'features.hooks': True, 'check_for_update_on_startup': False, 'sqlite_home': str(home)}
    for key, setting in (('model', 'model'), ('model_reasoning_effort', 'effort')):
        if settings.get(setting):
            config[key] = settings[setting]
    limit = provider.compact_limit(settings.get('model'))   # PROVIDER: where it compacts by itself (COMPACT_SHARE)
    if limit:
        config['model_auto_compact_token_limit'] = limit
    permission = settings.get('permissions') or 'ask'
    config['approval_policy'] = 'never' if permission in ('all', 'edits') else 'on-request'
    config['sandbox_mode'] = {'all': 'danger-full-access', 'plan': 'read-only'}.get(permission, 'workspace-write')
    config['sandbox_workspace_write.writable_roots'] = [str(board.home())]
    from . import lead
    if root and str(Path(root).resolve()) == lead.info(root)['lead']:
        config['sandbox_workspace_write.writable_roots'].append(str(lead.plan_root(root)))
    if root:
        config['sandbox_workspace_write.writable_roots'] += [str(p) for p in lead.workspaces(root)]
    for event, entries in providers.hook_entries(provider).items():
        config['hooks.' + event] = entries
    hook = shlex.join(providers.own_module('colony.codex_remote') + ['hook'])
    for event in ('PreToolUse', 'PostToolUse'):
        config['hooks.' + event] = config.get('hooks.' + event, []) + [
            {'matcher': '.*request_user_input.*', 'hooks': [{'type': 'command', 'command': hook}]}]
    config.update(helper_overrides(root, home, bench.effective(root) if tiers is None else tiers))
    return config


def helper_overrides(root, home, tiers):
    from . import providers, selection
    provider = providers.get('codex')
    # Immutable helper generations: preparing a pending launch cannot change the
    # overlays still used by an active app turn.
    pairs = {tier: selection.pair(pick) for tier, pick in tiers.items()}
    generation = hashlib.sha256(json.dumps(pairs, sort_keys=True).encode()).hexdigest()[:12]
    helper_root = home / 'colony-helpers' / generation
    provider.write_helpers(helper_root, tiers, project=root)
    config = {}
    for tier in tiers:
        name = provider.helper_name(tier)
        overlay = helper_root / '.codex' / 'agents' / (name + '.toml')
        config[f'agents.{name}.description'] = provider.HELPER_BRIEF[tier]
        config[f'agents.{name}.config_file'] = str(overlay)
    return config


SERVER_ONLY = ('sandbox_workspace_write.', 'sandbox_mode', 'approval_policy')


def console_config(config, *, resume=False):
    """What the console attached with --remote may be given. Codex 0.159.3 refuses workspace roots there
    ("configure additional workspace roots on the server"). A fresh console must receive permissions: it
    supplies its own defaults to thread/start, overriding the server's. A resumed console rejects permission
    overrides; attach() has already applied and checked them on that thread."""
    excluded = SERVER_ONLY if resume else ('sandbox_workspace_write.',)
    return {k: v for k, v in config.items() if not k.startswith(excluded)}


def flags(config):
    return [arg for k, v in config.items() for arg in ('-c', k + '=' + toml(v))]


AT_REST = ('idle', 'notLoaded', 'systemError')   # a thread's states with no turn running (its other one: active)


def idle(client):
    """Whether no thread the host has loaded is running a turn. One that ended in a system error runs nothing and
    stays that way (Nov 27: a helper's thread left so held its project's move to another program, as a turn still
    running); a state this doesn't know counts as running."""
    cursor = None
    while True:
        result = client.call('thread/loaded/list', dict(cursor=cursor, limit=100))
        for tid in result['data']:
            thread = client.call('thread/read', {'threadId': tid, 'includeTurns': False})['thread']
            if thread['status']['type'] not in AT_REST:
                return False
        cursor = result.get('nextCursor')
        if not cursor:
            return True


def drain(home, timeout=15):
    """One graceful-only signal: a turn racing the idle check is allowed to finish."""
    if not alive(home):
        return True
    record = read_json(home / 'colony-daemon.json')
    with Client(socket_for(home)) as client:
        if not idle(client):
            return False
    if not alive(home):
        return True
    os.kill(record['pid'], signal.SIGHUP)
    deadline = time.monotonic() + timeout
    while alive(home) and time.monotonic() < deadline:
        time.sleep(.1)
    return not alive(home)


def responsive(root, timeout=5):
    """Whether the project's app host is running and answers: a host that answers is running its turn, however
    quiet that turn is or however its console looks."""
    home = home_for(root)
    if not alive(home):
        return False
    try:
        with Client(socket_for(home), timeout=timeout) as client:
            client.call('remoteControl/status/read')
        return True
    except (RPCError, OSError, ValueError):
        return False


def hosts(keep):
    """The pids of the running app hosts whose projects are in `keep`."""
    from . import board
    out = set()
    for home in board.codex_homes().glob('*'):
        record = read_json(home / 'colony-daemon.json')
        if record.get('project') and str(Path(record['project']).resolve()) in keep and alive(home):
            out.add(int(record['pid']))
    return out


def let_go(keep):
    """Stop each app host whose project is not in `keep` (resolved folders): one whose project moved to another
    program or left the board, which nothing ends otherwise (2026-10-28: KidsRPG's ran on for 5 days). Only once it is
    idle, so a turn the ChatGPT app is running finishes; one that answers nothing is stopped. The projects let go."""
    from . import board
    out = []
    for home in sorted(board.codex_homes().glob('*')):
        project = read_json(home / 'colony-daemon.json').get('project')
        if not project or not alive(home) or str(Path(project).resolve()) in keep:
            continue
        try:
            gone = drain(home)
        except (OSError, RPCError, ValueError):
            gone = home_for(project) == home and stop_host(project)
        if gone:
            out.append(project)
    return out


def stop_host(root, timeout=15):
    """Stop the project's app host whatever it is doing (a frozen one answers nothing): TERM, then KILL. The pid
    is signalled only while its start time still matches the record. Whether it is gone."""
    home = home_for(root)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not alive(home):
            return True
        try:
            os.kill(read_json(home / 'colony-daemon.json')['pid'], sig)
        except (OSError, KeyError):
            pass
        deadline = time.monotonic() + timeout
        while alive(home) and time.monotonic() < deadline:
            time.sleep(.1)
    return not alive(home)


def start(root, home, source, config, *, cwd=None, project=True):
    from . import board
    command = ['codex', 'app-server', '--listen', 'unix://' + str(socket_for(home)), '--remote-control', *flags(config)]
    log = os.open(home / 'colony-daemon.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    env = environment(root, home, source)
    if not project:
        # An installation repair host is not a registered project console.
        env.pop('COLONY_PROJECT', None)
        env.pop('COLONY_CONSOLE', None)
    try:
        process = subprocess.Popen(command, cwd=cwd if cwd is not None else workdir(root), env=env,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        _processes[process.pid] = process
    finally:
        os.close(log)
    atomic_json(home / 'colony-daemon.json', dict(pid=process.pid, start=process_start(process.pid),
                                                 fingerprint=fingerprint(config, source), project=str(root)))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RemoteError('Codex remote host did not start; see its project daemon log')
        if socket_for(home).exists():
            try:
                return Client(socket_for(home))
            except (RPCError, OSError):
                pass
        time.sleep(.1)
    raise RemoteError('Codex remote host is still starting; no second host was started')


def fingerprint(config, source):
    from . import providers
    content = json.dumps(config, sort_keys=True) + (providers.get('codex').version() or '')
    path = source / 'config.toml'
    if path.exists():
        content += path.read_text()
    return hashlib.sha256(content.encode()).hexdigest()


def trust_hooks(client, root, config):
    from . import board
    commands = {h['command'] for k, entries in config.items() if k.startswith('hooks.')
                for entry in entries for h in entry['hooks']}
    result = client.call('hooks/list', {'cwds': [str(workdir(root))]})
    hooks = [h for entry in result['data'] for h in entry['hooks'] if h.get('command') in commands]
    expected = sum(len(entry['hooks']) for k, entries in config.items() if k.startswith('hooks.') for entry in entries)
    if len(hooks) != expected or any(not h['enabled'] for h in hooks):
        raise RemoteError('Codex did not load every project hook')
    updates = {h['key']: {'trusted_hash': h['currentHash']} for h in hooks if h['trustStatus'] != 'trusted'}
    if updates:
        if not board.registry()['settings']['trust']:
            raise RemoteError('Review the project hooks in /hooks before using app access')
        client.call('config/batchWrite', {'edits': [{'keyPath': 'hooks.state', 'value': updates, 'mergeStrategy': 'upsert'}],
                                         'reloadUserConfig': True})


def attach(client, root, config, resume):
    from . import board, console
    params = dict(cwd=str(workdir(root)), model=config.get('model'),
                  approvalPolicy=config['approval_policy'], sandbox=config['sandbox_mode'],
                  config={'model_reasoning_effort': config.get('model_reasoning_effort')})
    if resume:
        params.update(threadId=resume, excludeTurns=True)
    result = client.call('thread/resume' if resume else 'thread/start', params)
    if (result['model'] != config.get('model') or result.get('reasoningEffort') != config.get('model_reasoning_effort')
            or result['approvalPolicy'] != config['approval_policy']
            or result['sandbox']['type'] != {'danger-full-access': 'dangerFullAccess', 'read-only': 'readOnly',
                                             'workspace-write': 'workspaceWrite'}[config['sandbox_mode']]):
        raise RemoteError('Codex returned different session settings; attachment stopped')
    thread = result['thread']
    atomic_json(home_for(root) / 'colony-thread.json', {'thread': thread['id']})
    client.call('thread/name/set', {'threadId': thread['id'], 'name': label(root)})
    if thread.get('path'):
        console.remember(root, thread['id'], thread['path'])
    return thread['id']


def launch(root, settings, resume=None):
    from . import console, providers
    provider = providers.get('codex')
    source = Path(os.environ.get('COLONY_CODEX_SOURCE_HOME') or provider.config_home()).resolve()
    home = home_for(root)
    owned = read_json(home / 'colony-transfer.json').get('state') == 'published' or (home / 'colony-owned').exists()
    remote = settings.get('remote', True)
    tiers = json.loads(os.environ.get(console.HELPER_PAIRS_ENV, 'null'))
    try:
        version = provider.version()
        if not sys.platform.startswith('linux') or not supported_version(version):
            if needs_check(version) and check_wanted(remote):
                start_check()
            raise RemoteError(UNTESTED + ', '.join(TESTED_VERSIONS))
        if not remote:
            if not drain(home):
                raise RemoteError('Remote off is pending until the running app turn finishes')
            report(home, root, 'off')
            return local(root, settings, resume, home if owned else source, tiers=tiers)
        config = overrides(root, home, settings, tiers=tiers)
        if alive(home):
            previous = read_json(home / 'colony-daemon.json')
            if previous.get('fingerprint') != fingerprint(config, source):
                if not drain(home):
                    raise RemoteError('New settings are pending until the app turn finishes')
        # A new conversation is started by the console itself: Codex writes a thread only once it has a turn, so
        # a thread started here first could not be resumed. Its first hook records it (accepts_hook).
        fresh = not resume
        if fresh:
            (home / 'colony-thread.json').unlink(missing_ok=True)
        if not alive(home):
            prepare_home(root, home, source)
            if resume and not owned:
                transfer(source, home, resume)
                owned = True
            with start(root, home, source, config) as client:
                trust_hooks(client, root, config)
                if not fresh:
                    resume = attach(client, root, config, resume)
        else:
            with Client(socket_for(home)) as client:
                trust_hooks(client, root, config)
                if not fresh:
                    resume = attach(client, root, config, resume)
        (home / 'colony-owned').touch(mode=0o600)
        owned = True
        with Client(socket_for(home)) as client:
            remote_state = client.call('remoteControl/status/read')
        if remote_state['status'] in ('disabled', 'errored'):
            raise RemoteError('ChatGPT remote enrollment is unavailable; the conversation remains local')
        mode = 'connected' if remote_state['status'] == 'connected' else 'connecting'
        report(home, root, mode, server=remote_state.get('serverName'), thread=resume)
        offer_pairing(root)
        args = ['codex', '--remote', 'unix://' + str(socket_for(home)), '--no-alt-screen',
                *flags(console_config(config, resume=bool(resume))), *(['resume', resume] if resume else [])]
        os.execvpe(args[0], args, environment(root, home, source))
    except (RemoteError, RPCError, TransferError, OSError, ValueError, KeyError, sqlite3.Error, ImportError) as error:
        reason = str(error)
        report(home, root, 'pending' if alive(home) else 'local', reason, thread=resume)
        print('Colony: ' + reason, file=sys.stderr)
        if alive(home):
            # A live authoritative daemon must not acquire a competing local writer.
            try:
                stopped = drain(home)
            except (RPCError, OSError):
                stopped = False
            if not stopped:
                print('The app conversation is still running. Reopen this console when it finishes.', file=sys.stderr)
                return 1
        report(home, root, 'local', reason, thread=resume)
        owned = owned or read_json(home / 'colony-transfer.json').get('state') == 'published'
        return local(root, settings, resume, home if owned else source, tiers=tiers)


def local(root, settings, resume, home, *, tiers=None):
    from . import providers
    provider = providers.get('codex')
    source = Path(os.environ.get('COLONY_CODEX_SOURCE_HOME') or provider.config_home()).resolve()
    project_home = home_for(root)
    args = shlex.split(provider.local_command(label(root), settings, resume, root,
                                              register_helpers=home != project_home and tiers is None))
    config = {}
    if home == project_home:
        # Same persistent hook/helper configuration in embedded mode after remote off.
        config = overrides(root, home, settings, tiers=tiers)
    elif tiers is not None:
        config = helper_overrides(root, project_home, tiers)
    if config:
        index = args.index('resume') if 'resume' in args else len(args)
        args[index:index] = flags(config)
    help_text = subprocess.run(['codex', '--help'], capture_output=True, text=True).stdout
    if '--no-daemon' in help_text:
        args.insert(1, '--no-daemon')
    env = environment(root, home, source)
    # Local hooks use the same project thread record. A fresh console claims it on its first hook.
    thread_file = project_home / 'colony-thread.json'
    if resume:
        atomic_json(thread_file, {'thread': resume})
    else:
        thread_file.unlink(missing_ok=True)
    os.execvpe(args[0], args, env)


def hook():
    from . import board
    payload = json.load(sys.stdin)
    root = board.root_of()
    if not accepts_hook(root, payload):
        print('{}')
        return
    if 'request_user_input' in payload.get('tool_name', ''):
        args = payload.get('tool_input') or {}
        if isinstance(args, str):
            args = json.loads(args)
        text = '\n'.join(q.get('question') or q.get('title') or '' for q in args.get('questions', []))
        if payload.get('hook_event_name') == 'PreToolUse' and text:
            board.record_ask(root, payload.get('tool_use_id') or payload.get('turn_id'), text, explicit=True)
        elif payload.get('hook_event_name') == 'PostToolUse':
            response = payload.get('tool_response') or {}
            if isinstance(response, str):
                try:
                    response = json.loads(response)
                except ValueError:
                    response = {}
            if response.get('answers'):
                board.said(root, json.dumps(response['answers'], ensure_ascii=False))
                board.answer_asks(root, 'in the ChatGPT app or console')
    print('{}')


def accepts_hook(root, payload):
    """A helper's session must not replace the project's authoritative conversation."""
    from . import context
    if payload.get('agent_id') or payload.get('subagent') or '/subagents/' in payload.get('transcript_path', ''):
        return False
    if os.environ.get('COLONY_CONSOLE') != context.seat(root):
        return False
    expected = read_json(home_for(root) / 'colony-thread.json').get('thread')
    if not expected and payload.get('session_id'):
        # The console's own new conversation: its first hook makes it the project's authoritative thread.
        atomic_json(home_for(root) / 'colony-thread.json', {'thread': payload['session_id']})
        try:                                    # named for the project, as ChatGPT lists it
            with Client(socket_for(home_for(root))) as client:
                client.call('thread/name/set', {'threadId': payload['session_id'], 'name': label(root)})
        except (RPCError, OSError, ValueError):
            pass
        return True
    return not expected or payload.get('session_id') == expected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['launch', 'hook', 'check'])
    parser.add_argument('--project')
    parser.add_argument('--settings')
    parser.add_argument('--resume')
    args = parser.parse_args()
    if args.action == 'hook':
        return hook()
    if args.action == 'check':
        try:
            record = check_version()
        finally:
            if read_json(_check_path()).get('detached', {}).get('pid') == os.getpid():
                _record_check('detached', None)
        return 0 if record is None or record['passed'] else 1
    import fcntl
    home = home_for(args.project)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (home / 'colony-launch.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return launch(Path(args.project), json.loads(args.settings), args.resume)


if __name__ == '__main__':
    sys.exit(main())

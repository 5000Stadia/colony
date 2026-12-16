"""One declared project, one canonical plan and one switchable lead.

Agent conversations/settings remain private to their logical roots. Shared execution
records live beside the board registry, never in a branch's .board directory.
"""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess

from . import board
from .codex_transfer import atomic_json


IN_FLIGHT = ('working', 'handback', 'testing', 'landing', 'deploying')    # an assignment not yet landed


def location():
    return board.home() / 'leads.json'


def records():
    try:
        return json.loads(location().read_text())
    except FileNotFoundError:
        return {}


_SEEN = (None, None)        # the records as last parsed, with the bytes they came from


def _current():
    """The records for reading, parsed again only when the file's bytes changed: a page asks for its groups hundreds
    of times (the front page 437, each parse of the whole file: 4 s of a page's CPU, Nov 29). Not to be changed."""
    global _SEEN
    try:
        raw = location().read_bytes()
    except FileNotFoundError:
        return {}
    seen = _SEEN
    if seen[0] != raw:
        seen = _SEEN = (raw, json.loads(raw))
    return seen[1]


@contextmanager
def locked():
    location().parent.mkdir(parents=True, exist_ok=True)
    with location().with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        data = records()
        yield data
        atomic_json(location(), data)


def identity(root):
    return hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]


def _group(root):
    return next((g for g in _current().values() if root in g['members']), None)


def group(root):
    return board.plain_copy(_group(str(Path(root).resolve())))


def info(root):
    root = str(Path(root).resolve())
    return group(root) or dict(id=identity(root), canonical=root, members=[root], lead=root,
                              generation=0, owners={}, assignments={}, checkpoints=[], goals={}, paused=False)


def plan_root(root):
    root = Path(root).resolve()
    group = _group(str(root))
    return Path(group['canonical']) if group else root


def plan_path(root):
    return plan_root(root) / 'ROADMAP.md'


DETAILS = 'roadmap'                       # each item's full text, beside the plan: roadmap/R1.md (R143)
DETAILS_FILE = re.compile(r'R\d+\.md')


def details_path(root, item):
    return plan_path(root).parent / DETAILS / (item + '.md')


def details(root):
    """The plan's item details files as they stand: {'roadmap/R1.md': bytes}."""
    folder = plan_path(root).parent / DETAILS
    try:
        names = sorted(p.name for p in folder.iterdir() if DETAILS_FILE.fullmatch(p.name) and p.is_file())
    except OSError:
        return {}
    out = {}
    for name in names:
        try:
            out[DETAILS + '/' + name] = (folder / name).read_bytes()
        except OSError:
            continue
    return out


def is_details(path):
    """A repository path that is one of the plan's item details files."""
    path = Path(path)
    return path.parent.as_posix() == DETAILS and bool(DETAILS_FILE.fullmatch(path.name))


def revision_of(plan, files):
    """The plan's identity: its roadmap and its items' details. With no details files, the roadmap's own hash."""
    digest = hashlib.sha256(plan)
    for name in sorted(files):
        digest.update(b'\0' + name.encode() + b'\0' + hashlib.sha256(files[name]).digest())
    return digest.hexdigest()


def workspaces(root, *, active=True):
    g = info(root)
    mine = str(Path(root).resolve())
    return [Path(a['workspace']) for a in g['assignments'].values()
            if a['owner'] == mine and (not active or a['state'] in ('working', 'handback', 'testing', 'landing', 'deploying'))]


@contextmanager
def operation_lock(root, kind):
    """No model or wake-up is needed while another item holds integration."""
    g = info(root)
    if len(g['members']) == 1:
        yield
        return
    path = board.home() / 'locks' / (g['id'] + '-' + kind + '.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def commit_plan(root, message, *, actor=None, source=None, before_revision=None, expected_revision=None):
    """Record the canonical plan: locally for private projects, otherwise in its own Git commit."""
    g = require_lead(root, actor, landing=True)
    canonical = Path(g['canonical'])
    commit = None
    files = details(canonical)
    if source is None and actor is not None and str(Path(actor).resolve()) == g['lead']:
        # The lead's own edit, from its own command (Nov 24: each one came back to it as a changed plan): it knew
        # the plan where what it last saw is the plan as last recorded, so all that changed since is what it commits.
        source, before_revision, expected_revision = actor, last_recorded(canonical), revision(root)
    if board.is_private(canonical):
        plan = (canonical / 'ROADMAP.md').read_bytes()
        recorded_revision = revision_of(plan, files)
        entry = dict(at=board.now(), revision=recorded_revision, text=plan.decode('utf-8'), message=message,
                     source=str(Path(source).resolve()) if source else None)
        if files:                          # the details are the plan's text too: the record keeps them with it
            entry['details'] = {Path(name).stem: body.decode('utf-8') for name, body in files.items()}
        board.append(canonical, 'plan.jsonl', entry)
        recorded = recorded_revision == revision(root)
    else:
        # The roadmap with its items' details files, added, changed and removed together.
        tracked = [p for p in git(canonical, 'ls-files', '--', DETAILS + '/', check=False).splitlines() if is_details(p)]
        paths = ['ROADMAP.md'] + sorted(set(files) | set(tracked))
        git(canonical, 'add', '-A', '--', *paths)
        git(canonical, 'commit', '--only', '--no-verify', '-m', message,
            '--trailer', 'Colony-Agent: ' + Path(g['lead']).name, '--', *paths)
        commit = git(canonical, 'rev-parse', 'HEAD')
        recorded = all(git(canonical, 'hash-object', p) == git(canonical, 'rev-parse', commit + ':' + p)
                       if (canonical / p).exists() else not git(canonical, 'ls-tree', '--name-only', commit, '--', p, check=False)
                       for p in paths)
    # A stamped commit alone is not proof the agent knew the previous content:
    # an outside edit may already have been present before its own mutation.
    if (source is not None and str(Path(source).resolve()) == g['lead'] and before_revision
            and expected_revision == revision(root) and recorded):
        def credit(g):
            values = [g.get('engagements', {}).get(g['lead'], {})]
            values += [a for a in g['assignments'].values() if a['owner'] == g['lead']]
            for value in values:
                if value.get('looked_revision') == before_revision:
                    value['looked_revision'] = expected_revision
        update(root, credit, generation=g['generation'])
    return commit


def last_recorded(canonical):
    """The plan's revision as last recorded: at HEAD, or a private project's last plan record; None without one."""
    if board.is_private(canonical):
        try:
            last = (Path(canonical) / '.board' / 'plan.jsonl').read_text().splitlines()[-1]
            return json.loads(last).get('revision')
        except (OSError, ValueError, IndexError):
            return None

    def at_head(path):
        result = subprocess.run(['git', '-C', str(canonical), 'show', 'HEAD:' + path], capture_output=True)
        return result.stdout if not result.returncode else None
    plan = at_head('ROADMAP.md')
    if plan is None:
        return None
    names = [n for n in git(canonical, 'ls-tree', '--name-only', 'HEAD', DETAILS + '/', check=False).splitlines()
             if is_details(n)]
    return revision_of(plan, {n: at_head(n) or b'' for n in names})


def revision(root):
    path = plan_path(root)
    return revision_of(path.read_bytes() if path.exists() else b'', details(root))


def update(root, change, *, generation=None):
    with locked() as data:
        value = info_from(data, root)
        if generation is not None and value['generation'] != generation:
            raise ValueError('The project lead changed; read the current assignment before acting.')
        change(value)
        data[value['id']] = value
        return deepcopy(value)


def info_from(data, root):
    root = str(Path(root).resolve())
    value = next((g for g in data.values() if root in g['members']), None)
    return value if value is not None else dict(id=identity(root), canonical=root, members=[root], lead=root,
        generation=0, owners={}, assignments={}, checkpoints=[], goals={}, paused=False)


def require_lead(root, actor, landing=False):
    """The project's group, where actor is its lead. While the lead moves, nothing is assigned; with landing, the
    outgoing lead still commits the plan, as it was told to commit its work in flight (Nov 24: a handoff waited on a
    clean tree its plan change could not reach)."""
    g = info(root)
    if actor is not None and str(Path(actor).resolve()) != g['lead']:
        raise ValueError(f"Only {Path(g['lead']).name}, the lead, changes this project's plan or assignments. Propose the change to them.")
    if g.get('handoff') and not landing:
        raise ValueError('The lead handoff is still landing; assignments wait until it finishes.')
    return g


def notify(g, text, *, quiet=True, exclude=()):
    for member in g['members']:
        if member not in exclude and Path(member).exists():
            board.add_note(Path(member), None, text, author='colony', quiet=quiet)


STAMP = '''#!/bin/sh
# colony: stamp the agent that made this commit, so its own work isn't news to it in a catch-up (no tokens)
name=$(colony whoami 2>/dev/null) || exit 0
[ -n "$name" ] && git interpret-trailers --in-place --if-exists doNothing --trailer "Colony-Agent: $name" "$1"
exit 0
'''


def install_stamp(root):
    """In a shared project's repository, every commit names the agent that made it. A hook of the project's
    own is left alone."""
    g = info(root)
    if len(g['members']) < 2:
        return
    hooks = git(source_of(g), 'rev-parse', '--path-format=absolute', '--git-path', 'hooks', check=False)
    if not hooks:
        return
    path = Path(hooks) / 'prepare-commit-msg'
    if path.exists() and 'colony: stamp' not in path.read_text():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != STAMP:
        path.write_text(STAMP)
        path.chmod(0o755)


def pair(root, member, *, actor=None):
    root, member = Path(root).resolve(), Path(member).resolve()
    require_lead(root, actor)
    if member == root:
        return info(root)
    registered = {p.resolve() for p in board.projects()}
    if root not in registered or member not in registered:
        raise ValueError('Add both agent consoles to this board before pairing them.')
    other = group(member)
    if other and root.as_posix() not in other['members']:
        raise ValueError('That agent already belongs to another declared project.')
    current = info(root)
    source = Path(current.get('integration_root') or board.workdir(Path(current['canonical'])))
    fallback = current.get('integrated') or git(source, 'rev-parse', 'HEAD', check=False)
    completed = [i['id'] for i in board.items(board.roadmap(root)).values() if i['state'] in ('done', 'verify')]
    baselines = {m: dict(looked_at=git(board.workdir(Path(m)), 'rev-parse', 'HEAD', check=False) or fallback,
                         looked_items=completed, looked_revision=revision(root))
                 for m in set(current['members'] + [str(member)])}
    def add(g):
        if str(member) not in g['members']:
            g['members'].append(str(member))
        g.setdefault('plan_revision', revision(root))
        g.setdefault('integration_root', str(board.workdir(root)))
        for seat, baseline in baselines.items():
            g.setdefault('engagements', {}).setdefault(seat, baseline)
    g = update(root, add)
    install_stamp(root)
    notify(g, f"One shared project: {Path(g['lead']).name} is the lead. Read the single canonical Vision and roadmap at "
              f"{plan_path(root)}; do not copy it or use the roadmap in your branch. Other agents work only on assigned items.")
    return g


def fold(root, member, *, actor=None, why=''):
    """A project's other seat folds back into it (R189): one agent per project. The lead stays; the seat leaves the
    project, the items it owned are the lead's again, and its card comes off the board onto the Archived shelf, its
    folder and conversation kept. It waits while the seat has work in flight, its goal runs, or its turn does."""
    from . import continuation, nest, work
    root, member = Path(root).resolve(), Path(member).resolve()
    g = require_lead(root, actor)
    key = str(member)
    if key == g['lead']:
        raise ValueError('The lead does not fold into its own project; move the lead first.')
    if key not in g['members']:
        raise ValueError(f'{member.name} is not one of this project\'s agents.')
    if g.get('handoff'):
        raise ValueError('Folding waits for the lead handoff to land.')
    busy = sorted(i for i, a in g['assignments'].items() if a['owner'] == key and a['state'] in continuation.ASSIGNMENT_ACTIVE)
    if busy:
        raise ValueError(f'{member.name} still has {", ".join(busy)} in flight: it lands or hands it back first.')
    goal = (g.get('goals') or {}).get(key) or {}
    if goal.get('pending') or (goal.get('objective') and not goal.get('foreign') and goal.get('last_status') in (None, 'active')):
        raise ValueError(f"{member.name}'s goal is still running: it is stopped first.")
    if work.of(member).busy:
        raise ValueError(f'{member.name} is at work: it folds once its turn ends with nothing running.')

    owned = sorted(i for i, o in g.get('owners', {}).items() if o == key)

    def drop(g):
        g['members'].remove(key)
        for part in ('engagements', 'goals'):
            g.get(part, {}).pop(key, None)
        for item in [i for i, o in g.get('owners', {}).items() if o == key]:
            g['owners'].pop(item)
    g = update(root, drop, generation=g['generation'])
    nest.leave(member)
    board._archived(member, {'at': board.now(), 'why': why or f'folded back into {root.name}: one agent per project'})
    board.finish_closing(member)
    notify(g, f'{member.name} has folded back into {root.name}: this project has one agent again, you'
              + (f', and the items it owned are yours: {", ".join(owned)}' if owned else '')
              + '. Its folder and conversation are kept. Builds still go to whichever program colony places them on.',
           quiet=False)
    return g


def owner(root, item):
    g = info(root)
    return Path(g['owners'].get(item) or g['lead'])


def assign(root, item, member=None, *, actor=None):
    g = require_lead(root, actor)
    if item not in board.items(board.roadmap(root)):
        raise ValueError(f'No roadmap item {item}.')
    if member and str(Path(member).resolve()) not in g['members']:
        raise ValueError('An item owner must be a member of this shared project.')
    current = g['assignments'].get(item, {})
    if current.get('state') in ('working', 'handback', 'testing', 'landing', 'deploying'):
        raise ValueError('Land or integrate the existing assignment before changing its owner.')
    def change(g):
        if member:
            g['owners'][item] = str(Path(member).resolve())
        else:
            g['owners'].pop(item, None)
    value = update(root, change, generation=g['generation'])
    more = details_path(root, item)
    notify(value, f"{item} primary: {owner(root, item).name}. Read {plan_path(root)}"
                  + (f" and {more}" if more.exists() else '') + " at item start; "
                  'sync the item workspace before starting and before handback.')
    return value


def switch(root, member, *, words=''):
    member = str(Path(member).resolve())
    def change(g):
        if member not in g['members']:
            raise ValueError('Choose a declared member as the new lead.')
        if g.get('handoff'):
            raise ValueError('Finish the current lead handoff before requesting another.')
        if member == g['lead']:
            return
        g['generation'] += 1
        g['handoff'] = dict(outgoing=g['lead'], incoming=member, generation=g['generation'],
                            at=board.now(), words=words, state='landing')
    g = update(root, change)
    if g.get('handoff'):
        # Nov 24: the incoming lead read this as done, and acted as lead before the switch landed
        notify(g, f"The person is moving the lead from {Path(g['lead']).name} to {Path(member).name}; it has not "
                  f"moved yet. {Path(g['lead']).name} leads until colony says the switch has landed: finish and commit "
                  f"work in flight, and start no new item. {Path(member).name}: change no plan or assignment until "
                  'that notice comes. The canonical plan and checkpoints stay at '
                  f"{plan_path(root)}. The agent completing an item integrates, tests and delivers it under the shared lock.")
    return g


def finish_handoff(root, generation):
    """Called only after continuation verifies pause, idle and clean tracked work."""
    def change(g):
        handoff = g.get('handoff')
        if not handoff or handoff['generation'] != generation:
            raise ValueError('This handoff is no longer current.')
        g['lead'] = handoff['incoming']
        for item, value in g['assignments'].items():
            if (item not in g['owners'] and value['owner'] == handoff['outgoing']
                    and value['state'] in ('working', 'handback', 'testing', 'landing', 'deploying')):
                value.update(owner=handoff['incoming'], generation=g['generation'],
                             previous_owner=handoff['outgoing'])
                seen = g.get('engagements', {}).get(handoff['incoming'], {})
                value.update(looked_at=seen.get('looked_at') or value['base'],
                             looked_items=seen.get('looked_items', []),
                             looked_revision=seen.get('looked_revision', value['plan_revision']))
                value.pop('pending_look', None)
        g['last_handoff'] = dict(handoff, state='landed', landed_at=board.now())
        g.pop('handoff')
    g = update(root, change, generation=generation)
    notify(g, f"{Path(g['lead']).name} is now the project's only lead. Read the current Vision, roadmap, "
              f"notes, gates and unfinished work at {plan_path(root)}. Continue only the current agreed checkpoint; "
              'keep explicit item owners. The completing agent integrates, tests and delivers its item.')
    return g


def linked(root, first, second):
    items = board.items(board.roadmap(root))
    def ancestors(item, seen=None):
        seen = set() if seen is None else seen
        for previous in items.get(item, {}).get('links', []):
            if previous not in seen:
                seen.add(previous)
                ancestors(previous, seen)
        return seen
    return first == second or first in ancestors(second) or second in ancestors(first)


def git(root, *args, check=True):
    result = subprocess.run(['git', '-C', str(root), *args], text=True, capture_output=True)
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or 'Git could not complete this operation.')
    return result.stdout.strip()


# What colony's own wiring rewrites in a project's folder, tracked or not (its instructions, hooks and helper definitions,
# and its .board where a project commits that): a change there is colony's, never an agent's work in flight.
WIRING = ('CLAUDE.md', 'AGENTS.md', '.claude/settings.json', '.claude/agents/colony-*.md', '.codex/hooks.json',
          '.codex/agents/colony-*.toml', '.board/**')


def clean(root, wiring_aside=False):
    """No tracked change in the workspace; wiring_aside, none but colony's own wiring (WIRING). A lead handoff, a
    tested integration and a delivery from the live checkout wait only on agents' work: on Nov 24 four projects' leads
    could not move to Codex, and then one could not record its tested commit, each tree holding only the CLAUDE.md,
    helper definitions or tracked .board files colony itself had rewritten."""
    spec = ['--', '.', *(f':(exclude,glob){p}' for p in WIRING)] if wiring_aside else []
    return not git(root, 'status', '--porcelain', '--untracked-files=no', *spec, check=False)


def contains(root, commit, ancestor):
    """Whether commit already includes ancestor."""
    return subprocess.run(['git', '-C', str(root), 'merge-base', '--is-ancestor', ancestor, commit],
                          capture_output=True).returncode == 0


def source_of(g):
    return Path(g.get('integration_root') or board.workdir(Path(g['canonical'])))


def merge(workspace, target):
    return subprocess.run(['git', '-C', str(workspace), 'merge', '--no-edit', '--no-verify', target],
                          text=True, capture_output=True)


INSTRUCTIONS = ('AGENTS.md', 'CLAUDE.md')


@contextmanager
def instructions_aside(workspace, root=None):
    """Colony's wiring rewrites a project's tracked AGENTS.md or CLAUDE.md in place (a guidance change, dev mode), and
    git refuses a merge that would touch a file changed locally, so catch-up stalled on generated text (colony-codex's
    dev report, Nov 6 and 9). Around the merge, that local text is set aside: a copy is kept in the board's home, the
    files go back to HEAD, and afterwards each gets its local text back where the merge left the tracked file as it
    was. Where the merge changed it, the project is wired again (root), writing colony's part onto the new text, and
    the copy stays for anything that was more than colony's."""
    workspace = Path(workspace)
    dirty = [n for n in INSTRUCTIONS if git(workspace, 'ls-files', '--', n, check=False)
             and git(workspace, 'diff', '--name-only', 'HEAD', '--', n, check=False)]
    if not dirty:
        yield
        return
    before = git(workspace, 'rev-parse', 'HEAD')
    saved = {n: (workspace / n).read_bytes() if (workspace / n).exists() else None for n in dirty}
    keep = board.home() / 'instructions-before-sync'
    keep.mkdir(parents=True, exist_ok=True)
    stamp = board.now().replace(':', '')
    for n, text in saved.items():
        if text is not None:
            (keep / f"{stamp}-{hashlib.sha1(str(workspace).encode()).hexdigest()[:8]}-{n}").write_bytes(text)
    git(workspace, 'checkout', 'HEAD', '--', *dirty)
    try:
        yield
    finally:
        after = git(workspace, 'rev-parse', 'HEAD', check=False)
        rewire = False
        for n, text in saved.items():
            if after == before or (git(workspace, 'rev-parse', f'{before}:{n}', check=False)
                                   == git(workspace, 'rev-parse', f'{after}:{n}', check=False)):
                if text is None:
                    (workspace / n).unlink(missing_ok=True)
                else:
                    (workspace / n).write_bytes(text)
            else:
                rewire = True
        if rewire and root is not None:
            try:
                board.wire(root)
            except Exception:
                pass                          # the next wiring (a restart, the console's start) writes it


def conflicted(root, item, workspace, before, target, generation, *, member=None):
    """Record a conflicted merge's evidence, always leaving the workspace at its checkpoint."""
    try:
        return record_conflict(root, item, workspace, before, target, generation, member=member)
    finally:
        git(workspace, 'merge', '--abort', check=False)


def remove_workspace(source, workspace, branch):
    git(source, 'worktree', 'remove', '--force', str(workspace), check=False)
    if branch:
        git(source, 'branch', '-D', branch, check=False)


def tested(root, commit, checks, *, actor=None):
    g = require_lead(root, actor)
    source = Path(g.get('integration_root') or board.workdir(Path(g['canonical'])))
    commit = git(source, 'rev-parse', commit + '^{commit}')
    if commit != git(source, 'rev-parse', 'HEAD'):
        raise ValueError('Record the current completed integration commit, not another branch or revision.')
    if not checks.strip() or not clean(source, wiring_aside=True):
        raise ValueError('Record the checks and land tracked work before recording the tested integration.')
    def change(g):
        g['integrated'] = commit
        g['integrated_checks'] = checks.strip()
        g['integrated_at'] = board.now()
        g['completed_items'] = [i['id'] for i in board.items(board.roadmap(root)).values() if i['state'] in ('done', 'verify')]
    return update(root, change, generation=g['generation'])



def deployed(root, *, actor=None):
    """The recorded tested integration is what now runs where it is deployed (Dec 8, dev report: --deployed without
    --tested recorded nothing and said nothing, and a lead spent six calls finding the one that worked)."""
    g = require_lead(root, actor)
    if not g.get('integrated'):
        raise ValueError('No tested commit is recorded yet: colony lead --tested <full commit> --checks "what passed" '
                         '--deployed')
    update(root, lambda g: g.update(deployed_commit=g['integrated']), generation=g['generation'])
    return g['integrated']


def start_item(root, item, *, actor=None):
    g = info(root)
    if g.get('handoff') or g.get('paused'):
        raise ValueError('This project is paused or handing over its lead.')
    responsible = str(owner(root, item))
    if actor is not None and str(Path(actor).resolve()) not in (responsible, g['lead']):
        raise ValueError('Start only your assigned item.')
    items = board.items(board.roadmap(root))
    if item not in items or items[item]['state'] == 'done':
        raise ValueError('Choose an unfinished roadmap item.')
    old = g['assignments'].get(item)
    if old and old.get('state') == 'working':
        return sync_item(root, item, actor=actor)
    for iid, active in g['assignments'].items():
        if active['state'] in ('working', 'handback', 'testing', 'landing', 'deploying') and (active['owner'] == responsible or linked(root, item, iid)):
            raise ValueError(f'{iid} must land first; one item per helper and linked items run in sequence.')
    for previous in items[item].get('links', []):
        if items.get(previous, {}).get('state') not in (None, 'done', 'verify'):
            raise ValueError(f'{previous} must be built before {item} starts.')
    source = Path(g.get('integration_root') or board.workdir(Path(g['canonical'])))
    head = git(source, 'rev-parse', 'HEAD', check=False)
    base = g.get('integrated', '')
    if head and responsible != g['lead'] and not base:
        raise ValueError('Record the last completed and tested integration before engaging a helper.')
    base = base or head
    workspace = board.workdir(Path(responsible))
    branch = None
    if responsible != g['lead'] and base:
        workspace = board.items_home() / g['id'] / (item + '-' + str(g['generation']))
        branch = 'colony-item/' + g['id'] + '/' + item + '-' + str(g['generation'])
        if workspace.exists():
            if not old or old['state'] != 'integrated' or not clean(workspace):
                raise ValueError('The previous item workspace still exists; inspect and land it before reusing this item.')
            base = old['base']
        else:
            workspace.parent.mkdir(parents=True, exist_ok=True)
            git(source, 'worktree', 'add', '-b', branch, str(workspace), base)
            # Helpers have no working-file copy of the roadmap or its Vision.
            git(workspace, 'sparse-checkout', 'set', '--no-cone', '/*', '!/ROADMAP.md', '!/' + DETAILS + '/R*.md')
    elif responsible != g['lead']:
        workspace = source
        if any(a['state'] in ('working', 'handback') for a in g['assignments'].values()):
            raise ValueError('A shared non-git workspace runs one item at a time.')
    assignment = dict(item=item, owner=responsible, workspace=str(workspace), branch=branch, base=base,
                      plan_revision=revision(root), generation=g['generation'], state='working', at=board.now())
    seen = g.get('engagements', {}).get(responsible, {})
    assignment.update(looked_at=seen.get('looked_at') or base, looked_items=seen.get('looked_items', []),
                      looked_revision=seen.get('looked_revision', revision(root)))
    def register(g):
        for iid, active in g['assignments'].items():
            if active['state'] in ('working', 'handback', 'testing', 'landing', 'deploying') and (active['owner'] == responsible or linked(root, item, iid)):
                raise ValueError('Another linked assignment started; land it before this one.')
        g['assignments'][item] = assignment
        g.setdefault('development', []).append(dict(item=item, owner=responsible, at=board.now(),
                                                   generation=g['generation']))
    try:
        update(root, register, generation=g['generation'])
    except Exception:
        if branch and not old:
            remove_workspace(source, workspace, branch)
        raise
    # Instructions/hooks stay at the logical agent's root; generated provider
    # configuration must never become an item change in the integration branch.
    # A helper's brief only: the lead owns the plan (Nov 27: a lead's own item --start told it to propose plan changes
    # to itself).
    if responsible != g['lead']:
        board.add_note(Path(responsible), {'item': item}, f"You own only {item}, in {workspace}. Read the canonical plan at "
                       f"{plan_path(root)}. Colony syncs when you are engaged, to the last tested integration. "
                       f"Propose plan changes to {Path(g['lead']).name}.", author='colony')
    return sync_item(root, item, actor=actor)


def assignment(root, item, actor=None):
    g = info(root)
    value = g['assignments'].get(item)
    if not value:
        raise ValueError('Start this assigned item first.')
    if actor is not None and str(Path(actor).resolve()) not in (value['owner'], g['lead']):
        raise ValueError('This is another agent’s item.')
    return g, value


def conflict_recipient(g, path, item):
    # File provenance wins; then the latest current/previous item developer.
    # Ordered durable records avoid timestamps or provider/model judgements.
    for event in reversed(g.get('integrations', [])):
        if path in event.get('files', []) and event['owner'] in g['members']:
            return event['owner'], event['item']
    for event in reversed(g.get('development', [])):
        if event['item'] == item and event['owner'] in g['members']:
            return event['owner'], item
    return g['owners'].get(item) or g['lead'], item


def record_conflict(root, item, workspace, before, target, generation, *, member=None):
    g = info(root)
    ancestor = git(workspace, 'merge-base', before, target, check=False)
    stages = {}
    for entry in git(workspace, 'ls-files', '-u', '-z', check=False).split('\0'):
        if not entry:
            continue
        meta, path = entry.split('\t', 1)
        _, blob, stage = meta.split()
        stages.setdefault(path, {})[int(stage)] = blob
    files = []
    for path, blobs in sorted(stages.items()):
        recipient, affected_item = conflict_recipient(g, path, item)
        base, ours, theirs = (blobs.get(i) for i in (1, 2, 3))
        files.append(dict(path=path, base=base, ours=ours, theirs=theirs,
                          both_changed=base != ours and base != theirs,
                          recipient=recipient, item=affected_item))
    ident = hashlib.sha256(((item or member) + before + target).encode()).hexdigest()[:16]
    evidence = dict(id=ident, item=item, workspace=str(workspace), checkpoint=before,
                    target=target, ancestor=ancestor, files=files, at=board.now())
    error = ('Sync conflict; checkpoint ' + before + ' is preserved. ' +
             '; '.join(f"{f['path']} → {Path(f['recipient']).name}" for f in files))
    previous = g['assignments'][item] if item else g.get('engagements', {}).get(member, {})
    already = previous.get('conflict', {}).get('id') == ident
    def change(g):
        value = g['assignments'][item] if item else g.setdefault('engagements', {}).setdefault(member, {})
        value.update(sync_error=error, conflict=evidence)
    update(root, change, generation=generation)
    if not already:
        recipients = {f['recipient'] for f in files} or {g['lead']}
        for recipient in recipients:
            relevant = [f for f in files if f['recipient'] == recipient]
            detail = '\n'.join(f"{f['path']} ({f['item']}): base {f['base'] or 'absent'}, "
                               f"workspace {f['ours'] or 'absent'}, integrated {f['theirs'] or 'absent'}; "
                               f"both changed: {f['both_changed']}" for f in relevant)
            board.add_note(Path(recipient), {'item': item},
                           f"Resolve synchronization conflict {ident} for {item} in {workspace}. "
                           f"Shared ancestor {ancestor}; checkpoint {before}; tested target {target}.\n{detail}\n"
                           "The automatic merge was aborted. Resolve against the tested target and commit, then "
                           + ("run colony item " + item + " --sync" if item else "engage the helper again through its delivery hook")
                           + ". The helper checkpoint is retained.", author='colony')
    return error


def sync_item(root, item, *, actor=None):
    with operation_lock(root, 'item-' + item):
        g, value = assignment(root, item, actor)
        if value['state'] not in ('working', 'handback', 'testing', 'landing'):
            raise ValueError('This item is already integrated.')
        workspace = Path(value['workspace'])
        target = g.get('integrated') or value['base']
        head = git(workspace, 'rev-parse', 'HEAD', check=False)
        # The integration checkout is the lead's own: Colony never commits or merges its unfinished work.
        if (target and head and workspace.resolve() != source_of(g).resolve()
                and not contains(workspace, head, target)):
            if git(workspace, 'ls-files', '-u', check=False):
                raise ValueError('Finish the merge already in progress before Colony synchronizes this workspace.')
            # Preserve unfinished helper work before engagement, including new files.
            # The canonical plan and harness bookkeeping are never helper changes.
            checkpoint(workspace, f'Checkpoint {item} before Colony engagement sync', value['owner'])
            before = git(workspace, 'rev-parse', 'HEAD')
            prior = value.get('conflict') or {}
            if prior.get('checkpoint') == before and prior.get('target') == target:
                raise ValueError(value['sync_error'])
            with instructions_aside(workspace):
                result = merge(workspace, target)
                if result.returncode:
                    if git(workspace, 'ls-files', '-u', check=False):
                        error = conflicted(root, item, workspace, before, target, g['generation'])
                        if git(workspace, 'rev-parse', 'HEAD') != before:
                            raise ValueError('The engagement merge did not restore its checkpoint; inspect the workspace.')
                        raise ValueError(error)
                    git(workspace, 'merge', '--abort', check=False)
                    raise ValueError(result.stderr.strip() or result.stdout.strip())
        value.update(base=target, plan_revision=revision(root), synced_at=board.now())
        value.pop('sync_error', None)
        if value.get('conflict'):
            value['conflict']['resolved_at'] = board.now()
        def change(g):
            # Preserve independent receipt fields added while the Git lock was held.
            g['assignments'][item].update(value)
            g['assignments'][item].pop('sync_error', None)
        update(root, change, generation=g['generation'])
        return value

def checkpoint(workspace, message, member):
    def names(*args):
        result = subprocess.run(['git', '-C', str(workspace), *args], text=True, capture_output=True, check=True)
        return [p for p in result.stdout.split('\0') if p]
    blocked = {'.board', 'ROADMAP.md', '.codex', '.claude', 'AGENTS.md', 'CLAUDE.md'}
    changed = names('ls-files', '--modified', '--deleted', '--others', '--exclude-standard', '-z')
    changed += names('diff', '--cached', '--name-only', '-z')
    eligible = sorted({p for p in changed if Path(p).parts[0] not in blocked and not is_details(p)})
    if not eligible:
        return
    # Force only this explicit list: ignored new files never enter it unless
    # someone already staged them deliberately; harness files are filtered out.
    git(workspace, 'add', '--all', '-f', '--', *eligible)
    eligible = names('diff', '--cached', '--name-only', '-z', '--', *eligible)
    if eligible:
        # --only also protects excluded files that were already staged.
        git(workspace, 'commit', '--only', '--no-verify', '-m', message,
            '--trailer', 'Colony-Agent: ' + Path(member).name, '--', *eligible)


SUBJECTS = 20                       # commit subjects in one catch-up; the rest are counted


def catch_up_subjects(workspace, previous, target, member):
    if not previous or not target or previous == target:
        return []
    raw = git(workspace, 'log', '--no-merges', '--format=%s%x1f%(trailers:key=Colony-Agent,valueonly)%x00',
              previous + '..' + target, check=False)
    subjects = []
    for entry in raw.split('\0'):
        if '\x1f' not in entry:
            continue
        subject, source = entry.strip('\n').split('\x1f', 1)
        if source.strip() not in (str(member), Path(member).name):
            subjects.append(subject)
    return subjects[:SUBJECTS] + ([f'and {len(subjects) - SUBJECTS} more'] if len(subjects) > SUBJECTS else [])


def _looked(g, member, target, items, revision, *, mark, item=None):
    seat = g.setdefault('engagements', {}).setdefault(member, {})
    value = g['assignments'][item] if item else seat
    receipt = dict(looked_at=target, looked_items=items, looked_revision=revision)
    if mark:
        value.update(receipt)
        value.pop('pending_look', None)
        seat.update(receipt)
        seat.pop('pending_look', None)
    else:
        pending = dict(receipt, token=secrets.token_hex(16), generation=g['generation'], item=item,
                       assignment_at=value.get('at') if item else None,
                       member_before_revision=seat.get('looked_revision'),
                       item_before_revision=value.get('looked_revision'))
        value['pending_look'] = pending
        seat['pending_look'] = pending


def acknowledge_engagement(root, token=None):
    """Advance only the catch-up actually flushed by the engagement hook."""
    if not token or not group(root):
        return
    mine = str(Path(root).resolve())
    def acknowledge(g):
        seat = g.get('engagements', {}).get(mine, {})
        pending = seat.get('pending_look') or {}
        if pending.get('token') != token or pending.get('generation') != g['generation']:
            return
        def apply(value, before_revision):
            # An explicitly known own plan edit made after preparation stays
            # known; acknowledging an older snapshot cannot move it backward.
            seen = {key: pending[key] for key in ('looked_at', 'looked_items', 'looked_revision')}
            if value.get('looked_revision') != before_revision:
                seen.pop('looked_revision')
            value.update(seen)
            value.pop('pending_look', None)
        item = pending.get('item')
        value = g['assignments'].get(item, {})
        if (item and value.get('owner') == mine and value.get('at') == pending.get('assignment_at')
                and (value.get('pending_look') or {}).get('token') == token):
            apply(value, pending.get('item_before_revision'))
        apply(seat, pending.get('member_before_revision'))
    update(root, acknowledge)


def engage(root, *, mark=True, with_receipt=False):
    """Catch up on engagement; deferred output can return its exact receipt token."""
    text, token = _engage(root, mark=mark)
    return (text, token) if with_receipt else text


def _engage(root, *, mark):
    """Called by a scoped delivery hook, never by a model or a periodic wake."""
    g = group(root)
    mine = str(Path(root).resolve())
    if not g:
        return '', None
    jobs = [a for a in g['assignments'].values() if a['owner'] == mine and a['state'] == 'working']
    if not jobs:
        return _engage_member(root, mark=mark)
    job = jobs[0]
    target = g.get('integrated') or job['base']
    previous = job.get('looked_at') or job['base']
    seen_plan = revision(root)
    completed = list(g.get('completed_items', []))
    plan_changed = job.get('looked_revision', job['plan_revision']) != seen_plan
    if not job.get('looked_at') or not job.get('looked_revision'):
        # Keep the baseline even when sync succeeds but hook output fails.
        update(root, lambda g: g['assignments'][job['item']].update(
            looked_at=previous, looked_revision=job.get('looked_revision', job['plan_revision'])), generation=g['generation'])
    try:
        synced = sync_item(root, job['item'], actor=root)
    except ValueError as error:
        return str(error), None
    done = [iid for iid in completed if iid not in job.get('looked_items', [])
            and g['assignments'].get(iid, {}).get('owner') != mine]
    subjects = catch_up_subjects(Path(job['workspace']), previous, target, mine)
    def save_look(g):
        g['assignments'][job['item']] = synced
        _looked(g, mine, target, completed, seen_plan, mark=mark, item=job['item'])
    updated = update(root, save_look, generation=g['generation'])
    token = None if mark else updated['engagements'][mine]['pending_look']['token']
    if not subjects and not done and not plan_changed:
        return '', token
    return ('Colony synchronized your item workspace to the last completed and tested integration ' + target
            + '. Since you last looked: ' + ('items ' + ', '.join(done) + '; ' if done else '')
            + ('; '.join(subjects) or 'no new commit subjects')
            + ('; canonical Vision/roadmap changed' if plan_changed else '')
            + '. Read only the canonical plan at ' + str(plan_path(root)) + '.'), token


def _engage_member(root, *, mark):
    """An existing member branch catches up even without a development item.

    This runs only on engagement. It creates neither a goal nor an item workspace.
    """
    mine = str(Path(root).resolve())
    with operation_lock(root, 'engagement-' + identity(root)):
        g = info(root)
        target = g.get('integrated')
        seen_plan = revision(root)
        completed = list(g.get('completed_items', []))
        value = g.get('engagements', {}).get(mine, {})
        workspace = board.workdir(root)
        before = git(workspace, 'rev-parse', 'HEAD', check=False)
        if not target or not before:
            return '', None
        previous = value.get('looked_at') or before
        if not value.get('looked_at'):
            value['looked_at'] = previous
            update(root, lambda g: g.setdefault('engagements', {}).__setitem__(mine, value), generation=g['generation'])
        source = Path(g.get('integration_root') or board.workdir(Path(g['canonical'])))
        if git(workspace, 'ls-files', '-u', check=False):
            return 'Finish the merge already in progress before Colony synchronizes this workspace.', None
        if workspace.resolve() != source.resolve() and git(workspace, 'merge-base', before, target, check=False) != target:
            checkpoint(workspace, 'Checkpoint agent before Colony engagement sync', mine)
            before = git(workspace, 'rev-parse', 'HEAD')
            conflict = value.get('conflict') or {}
            if conflict.get('checkpoint') == before and conflict.get('target') == target:
                return value['sync_error'], None
            with instructions_aside(workspace, root):
                result = merge(workspace, target)
                if result.returncode:
                    if git(workspace, 'ls-files', '-u', check=False):
                        return conflicted(root, None, workspace, before, target, g['generation'], member=mine), None
                    git(workspace, 'merge', '--abort', check=False)
                    return 'Engagement sync could not finish: ' + (result.stderr.strip() or result.stdout.strip()), None
        done = [iid for iid in completed if iid not in value.get('looked_items', [])
                and g['assignments'].get(iid, {}).get('owner') != mine]
        subjects = catch_up_subjects(workspace, previous, target, mine)
        # Dec 16: in a project of one, every plan change is the lead's own edit (or comes with its own note), and
        # the same line reached it on up to 15 turns of one context window: only a group's other members are told
        plan_changed = (len(g['members']) > 1
                        and value.get('looked_revision', value.get('plan_revision')) != seen_plan)
        value.pop('sync_error', None)
        def save_look(g):
            g.setdefault('engagements', {})[mine] = value
            _looked(g, mine, target, completed, seen_plan, mark=mark)
        updated = update(root, save_look, generation=g['generation'])
        token = None if mark else updated['engagements'][mine]['pending_look']['token']
        if not subjects and not done and not plan_changed:
            return '', token
        return (f'Colony engagement catch-up to tested integration {target}. '
                + ('Completed items: ' + ', '.join(done) + '. ' if done else '')
                + '; '.join(subjects) + ('; canonical plan changed' if plan_changed else '')
                + ('.' if mine == g['lead'] and not g.get('active_checkpoint') else
                   '. Continue only the current bounded version.' if mine == g['lead'] else
                   '. No item is assigned; continue only this conversation, without a project goal.')), token


def handback(root, item, *, actor=None):
    value = sync_item(root, item, actor=actor)
    workspace = Path(value['workspace'])
    # the lead's own checkout carries wiring colony rewrote (Nov 24: a moved lead's finished item could not be handed
    # back), as tested and delivery see it; a helper's worktree is the item's alone
    own = workspace.resolve() == source_of(info(root)).resolve()
    if not clean(workspace, wiring_aside=own):
        raise ValueError('Commit the finished item before handback.')
    value.update(state='handback', commit=git(workspace, 'rev-parse', 'HEAD', check=False), handed_at=board.now())
    g = update(root, lambda g: g['assignments'].__setitem__(item, value), generation=info(root)['generation'])
    notify(g, f"{item} handed back by {Path(value['owner']).name} at {value['commit'] or workspace}. "
              'The completing agent now integrates, tests and delivers it under Colony’s shared integration lock.', quiet=True,
              exclude=[value['owner']])
    return value


def integrate(root, item, tests, *, actor=None, deploy='', push=False):
    """The completing agent owns integration; other finishers wait in flock.

    The candidate is merged and tested in Colony's own detached worktree, never in anyone's checkout, and the
    branch moves only by fast-forward to exactly the commit that passed. Failed checks change nothing.
    """
    with operation_lock(root, 'integration'):
        g, value = assignment(root, item, actor)
        if actor is not None and str(Path(actor).resolve()) != value['owner']:
            raise ValueError('The agent completing this item integrates it.')
        if g.get('handoff') or g.get('paused'):
            raise ValueError('Integration waits for the lead handoff or project pause.')
        if value['state'] not in ('handback', 'testing', 'landing', 'deploying') or not tests.strip():
            raise ValueError('Hand back the item and supply its repository test command before integration.')
        source = source_of(g)
        branch = g.get('integration_branch') or git(source, 'symbolic-ref', '--short', 'HEAD')
        tip = git(source, 'rev-parse', 'refs/heads/' + branch)
        if value['state'] == 'landing' and value.get('tip') != tip:
            value['state'] = 'testing'                      # the branch moved since the checks: test again
        if value['state'] in ('handback', 'testing'):
            value = sync_item(root, item, actor=actor)
            workspace = Path(value['workspace'])
            value['commit'] = git(workspace, 'rev-parse', 'HEAD', check=False) or tip
            if value['branch'] and any(p == 'ROADMAP.md' or is_details(p) for p in git(
                    workspace, 'diff', '--name-only', value['base'] + '...' + value['commit']).splitlines()):
                raise ValueError('A helper changed a roadmap copy. Propose that change to the lead.')
            bench = board.items_home() / g['id'] / 'integration'
            if not (bench / '.git').exists():
                shutil.rmtree(bench, ignore_errors=True)
                git(source, 'worktree', 'prune', check=False)
                bench.parent.mkdir(parents=True, exist_ok=True)
                git(source, 'worktree', 'add', '--detach', str(bench), tip)
            git(bench, 'checkout', '--detach', '--force', tip)
            git(bench, 'clean', '-fdq')
            if not contains(bench, tip, value['commit']):
                result = merge(bench, value['commit'])
                if result.returncode:
                    if git(bench, 'ls-files', '-u', check=False):
                        raise ValueError(conflicted(root, item, bench, tip, value['commit'], g['generation']))
                    git(bench, 'merge', '--abort', check=False)
                    raise ValueError(result.stderr.strip() or result.stdout.strip())
            candidate = git(bench, 'rev-parse', 'HEAD')
            value.update(state='testing', testing_commit=candidate, tip=tip)
            update(root, lambda g: g['assignments'][item].update(value), generation=g['generation'])
            result = subprocess.run(shlex.split(tests), cwd=bench, text=True, capture_output=True)
            if result.returncode or not clean(bench):
                said = (result.stdout + result.stderr)[-4000:]
                # a failed check and a check that left the tree changed are different findings: say which
                error = ((said or f'The check command exited {result.returncode} and printed nothing.') if result.returncode
                         else 'Checks changed tracked files; land them and re-test.' + ('\n' + said if said else ''))
                update(root, lambda g: g['assignments'][item].update(test_error=error), generation=g['generation'])
                raise ValueError('Integration checks failed; the item remains unaccepted.\n' + error)
            value.update(state='landing', tests=tests, checked_at=board.now())
            value.pop('test_error', None)
            update(root, lambda g: g['assignments'][item].update(value), generation=g['generation'])
        if value['state'] == 'landing':
            commit = value['testing_commit']
            if git(source, 'rev-parse', 'refs/heads/' + branch) != value['tip']:
                raise ValueError(f'{branch} moved while the checks ran; integrate again to test the new tip.')
            if git(source, 'symbolic-ref', '--short', 'HEAD', check=False) == branch:
                # Fast-forward keeps the checkout's uncommitted work; git refuses if it would be overwritten.
                result = subprocess.run(['git', '-C', str(source), 'merge', '--ff-only', commit], text=True, capture_output=True)
                if result.returncode:
                    raise ValueError(f'The tested commit {commit} could not fast-forward {branch} in {source}: '
                                     + (result.stderr.strip() or result.stdout.strip()) + ' Integrate again once that is clear.')
            else:
                git(source, 'update-ref', 'refs/heads/' + branch, commit, value['tip'])
            value.update(state='deploying' if deploy or push else 'integrated', integrated=commit)
            def accepted(g):
                g['assignments'][item] = value
                g['integrated'] = commit
                g['integrated_checks'] = tests
                g['integrated_at'] = board.now()
                g['integration_branch'] = branch
                g['completed_items'] = [i['id'] for i in board.items(board.roadmap(root)).values() if i['state'] in ('done', 'verify')]
                g.setdefault('integrations', []).append(dict(item=item, owner=value['owner'], commit=commit,
                    files=git(source, 'diff', '--name-only', value['base'] + '...' + value['commit']).splitlines() if value['commit'] else [],
                    at=board.now()))
            update(root, accepted, generation=g['generation'])
            if value['branch']:
                remove_workspace(source, Path(value['workspace']), value['branch'])
        if deploy:
            # Delivery runs from the live checkout, so it must hold exactly the tested commit: preserved lead work
            # is kept, never published.
            here, tested_commit = git(source, 'rev-parse', 'HEAD'), info(root)['integrated']
            if here != tested_commit or not clean(source, wiring_aside=True):
                raise ValueError(f'Delivery waits: {source} must be exactly the tested commit {tested_commit[:12]} with no '
                                 'uncommitted tracked changes. Land or set aside that work, then integrate again to deliver.')
            result = subprocess.run(shlex.split(deploy), cwd=source, text=True, capture_output=True)
            if result.returncode:
                raise ValueError('Delivery failed; tested work is preserved and no push was attempted.\n' + (result.stdout + result.stderr)[-4000:])
            update(root, lambda g: g['assignments'][item].update(deployed=True, deployed_commit=g['integrated']), generation=g['generation'])
        if push:
            git(source, 'push', 'origin', value.get('integrated', 'HEAD') + ':refs/heads/' + branch)
        update(root, lambda g: g['assignments'][item].update(state='integrated', pushed=push), generation=g['generation'])
        return info(root)['assignments'][item]


def observe(root):
    g = group(root)
    if not g:
        return
    current = revision(root)
    if current != g.get('plan_revision'):
        update(root, lambda g: g.update(plan_revision=current), generation=g['generation'])


def role_text(root):
    g = info(root)
    mine = str(Path(root).resolve())
    if len(g['members']) == 1:
        return (f"You are this project's agent. Read {plan_path(root)}. Present the current checkpoint, then start "
                "the next approved work when it is ready. Respect review and pause points." if g['checkpoints'] else '')
    jobs = [a for a in g['assignments'].values() if a['owner'] == mine and a['state'] in ('working', 'handback', 'testing', 'landing', 'deploying')]
    text = (f"One shared project; only {Path(g['lead']).name} is the lead. Canonical Vision and roadmap: "
            f"{plan_path(root)}. Never read/copy the roadmap in a helper branch. Ownership generation {g['generation']}.")
    if mine == g['lead']:
        text += ' You own the whole roadmap except explicit item assignments. Each completing agent integrates and delivers its item under the shared lock, within the person’s delivery permissions.'
    elif jobs:
        text += '\nYou own only: ' + '; '.join(f"{a['item']} in {a['workspace']} ({a['state']})" for a in jobs)
        text += '. Colony syncs on engagement, without a model call. Propose Vision/roadmap/other-item changes to the lead.'
    else:
        text += ' You are a helper with no active item workspace: the person\'s direct requests come first; otherwise wait for an assigned item (colony item Rn --start), taking no other project work and setting no project-wide goal. Route plan and Vision changes to the lead.'
    return text

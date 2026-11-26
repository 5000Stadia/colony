"""Bounded completed versions and candidate-bound human stopping points."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import urllib.request

from . import board, lead

LATER = re.compile(r'\blater\b', re.I)


def current(root):
    g = lead.info(root)
    return next((c for c in g['checkpoints'] if c['id'] == g.get('active_checkpoint')), None)


def unscheduled(root):
    """Items no default version takes: under a heading that is no M-numbered milestone, or one named Later."""
    path, out, section, sub = lead.plan_path(root), set(), '', ''
    for line in (path.read_text() if path.exists() else '').splitlines():
        if line.startswith('## '):
            section, sub = line, ''
        elif line.startswith('###'):
            sub = line
        elif (m := board.ITEM.match(line)) and (not board.MILESTONE.match(section) or LATER.search(section + sub)):
            out.add(m[2])
    return out


def define(root, milestone, outcome, definition, check='', *, items=None, mode='approval', words='', actor=None):
    g = lead.require_lead(root, actor)
    m = next((m for m in board.roadmap(root)['milestones'] if m['id'] == milestone), None)
    if not m or LATER.search(m['title']):
        raise ValueError('Choose an authorized milestone; Later does not start automatically.')
    if not items and not re.fullmatch(r'M\d+(?:\.\d+)?', milestone):
        raise ValueError('Only an M-numbered milestone supplies its items by default; name them with --items.')
    unfinished = [i['id'] for i in m['items'] if i['state'] != 'done']
    selected = list(items) if items else [i for i in unfinished if i not in unscheduled(root)]
    if not selected or not set(selected) <= set(unfinished):
        raise ValueError('The checkpoint must include unfinished items in that milestone.')
    if not outcome.strip() or not definition.strip() or mode not in ('approval', 'check-in'):
        raise ValueError('Name the completed form, its definition of done and approval/check-in mode.')
    ident = milestone + (('-' + '-'.join(selected)) if items else '')
    old = next((c for c in g['checkpoints'] if c['id'] == ident), None)
    if old and old['state'] not in ('planned', 'accepted'):
        raise ValueError('Pause and settle the current version before changing its boundary.')
    checkpoint = dict(id=ident, milestone=milestone, outcome=outcome.strip(), definition=definition.strip(),
                      check=check.strip(), items=selected, mode=mode, words=words.strip(), assumed=not bool(words.strip()),
                      state='planned', run=0, at=board.now())
    def change(g):
        g['checkpoints'] = [c for c in g['checkpoints'] if c['id'] != ident] + [checkpoint]
    lead.update(root, change, generation=g['generation'])
    return checkpoint


def start(root, checkpoint, *, actor=None, source=None):
    g = lead.require_lead(root, actor)
    value = next((c for c in g['checkpoints'] if c['id'] == checkpoint), None)
    if not value or value['state'] not in ('planned', 'corrections'):
        raise ValueError('Choose a planned version, or finish the current review.')
    active = current(root)
    if active and active['id'] != checkpoint and active['state'] != 'accepted':
        raise ValueError('The current version must finish before another starts.')
    def change(g):
        g['active_checkpoint'] = checkpoint
        g['paused'] = False
        g.pop('paused_by', None)
        for c in g['checkpoints']:
            if c['id'] == checkpoint:
                c.update(state='active', run=c['run'] + 1, started_at=board.now(), scope_revision=lead.revision(root))
    g = lead.update(root, change, generation=g['generation'])
    if source is None or str(Path(source).resolve()) != g['lead']:
        board.add_note(Path(g['lead']), None, 'Continue only to this completed version: ' + value['outcome']
                       + '. Definition of done: ' + value['definition'] + '. Included items: ' + ', '.join(value['items'])
                       + '. Stop there for the person; do not start Later or another version.', author='colony')
    return current(root)


def objective(root, member):
    g, c = lead.info(root), current(root)
    if not c:
        return None
    member = str(Path(member).resolve())
    scope = c['items']
    if member != g['lead']:
        job = next((a for a in g['assignments'].values() if a['owner'] == member and a['state'] in ('working', 'handback', 'testing', 'landing', 'deploying')
                    and a['item'] in scope), None)
        if not job:
            return None
        return (f"Colony {g['id']} generation {g['generation']} {c['id']} run {c['run']}: complete only {job['item']} "
                f"in {job['workspace']}, verify it, commit and hand it back with colony item {job['item']} --handback, "
                'then integrate, test and deliver it with colony item --integrate under the shared lock. '
                "Stop after delivery; do not take another item.")
    coordination = (' Respect assigned helpers; completing item agents integrate, test and deliver their work. '
                    'Wait for assigned hand-ins. ' if len(g['members']) > 1 else ' ')
    return (f"Colony {g['id']} generation {g['generation']} {c['id']} run {c['run']}: {c['outcome']}. "
            f"Done means: {c['definition']}. Work only on {', '.join(scope)}." + coordination +
            'Stop at the integrated completed version for human review with colony progress --ready. '
            'Respect open decisions and usage resets. '
            'Do not continue into another version or Later without the person’s direction.')


def hold(root, member):
    g, c = lead.info(root), current(root)
    member = str(Path(member).resolve())
    if g.get('handoff'):
        return 'lead handoff'
    if g.get('paused'):
        by = g.get('paused_by')                 # Nov 24: a lead's own hold read as the person's pause on their board
        return f"paused by {by['by']}" + (f": {by['why']}" if by['why'] else '') if by else 'person paused'
    if any(a.get('sync_error') for a in g['assignments'].values()
           if a['owner'] == member or member == g['lead']):
        return 'unresolved synchronization conflict'
    if any(a.get('sync_error') for who, a in g.get('engagements', {}).items()
           if who == member or member == g['lead']):
        return 'unresolved synchronization conflict'
    if not c:
        return 'no bounded version selected'
    if c['state'] not in ('active', 'corrections'):
        if c['state'] == 'review':
            return 'version changed since presented: present it again' if stale(root, c, g) else 'version waiting for human review'
        return 'version stopped'
    from . import usage, context
    if member in usage.paused():
        return 'usage pause'
    if context.refreshing(member):
        return 'context refresh'
    for source in g['members']:
        if any(board.due(gate) and (not gate.get('item') or gate['item'] in c['items']) for gate in board.gates(Path(source))):
            return 'blocking decision'
        if source == member and board.asks(Path(source)):
            return 'question for the person'
    if member != g['lead']:
        actionable = any(a['owner'] == member and a['item'] in c['items'] and
                         a['state'] in ('working', 'handback', 'testing', 'landing', 'deploying') for a in g['assignments'].values())
        return None if actionable else 'helper assignment delivered'
    if any(a['owner'] == member and a['item'] in c['items'] and a['state'] in ('handback', 'testing', 'landing', 'deploying')
           for a in g['assignments'].values()):
        return None
    items = board.items(board.roadmap(root))
    remaining = [items[i] for i in c['items'] if i in items and items[i]['state'] not in ('done', 'verify')]
    if not remaining:
        return 'waiting for integration/deployment and review evidence'
    runnable = []
    for item in remaining:
        if str(lead.owner(root, item['id'])) != member:
            assigned = g['assignments'].get(item['id'])
            if (not assigned or assigned['state'] == 'integrated') and all(
                    items.get(previous, {}).get('state') in (None, 'done', 'verify') for previous in item['after']):
                return None  # The lead can engage/start its helper, without doing the helper's item.
            continue
        if all(items.get(previous, {}).get('state') in (None, 'done', 'verify') for previous in item['after']):
            runnable.append(item)
    if not runnable:
        return 'waiting for an assigned helper or predecessor'
    return None


def held_items(root):
    c = current(root)
    return set(c['items']) if c and c['state'] in ('active', 'corrections', 'review') else set()


def artifact_path(artifact, root=None):
    """A presented file, found from anywhere: one named relative to its project resolves there, where the board runs
    in its own folder (Nov 25: a version presented as print/out/x.pdf read as missing to every approval)."""
    path = Path(artifact).expanduser()
    return path if path.is_absolute() or root is None else board.workdir(Path(root)) / path


def artifact_identity(artifact, root=None):
    path = artifact_path(artifact, root)
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    return None


def stale(root, c, g=None):
    """What changed since this version was presented that its approval rests on, in the person's terms; None when
    nothing did. The rest of the plan moves on while a sign-off waits, as the project keeps working: on Nov 25 every
    version shown hours before was refused because any line of the plan had changed."""
    g, evidence = g or lead.info(root), c.get('candidate')
    if not evidence:
        return None
    if evidence['artifact_hash'] != artifact_identity(evidence['artifact'], root):
        return 'the completed work was changed or moved'
    deployed = evidence['deployed'] and evidence['commit'] != g.get('deployed_commit') and not any(
        a.get('deployed_commit') == evidence['commit'] for a in g['assignments'].values())
    if evidence['commit'] != g.get('integrated', '') or deployed:
        return 'newer work was built on top of it'
    items = board.items(board.roadmap(root))
    reopened = [i for i in c['items'] if items.get(i, {}).get('state') not in ('done', 'verify')]
    if reopened:
        return ', '.join(reopened) + (' is' if len(reopened) == 1 else ' are') + ' no longer finished in the plan'
    return None


def ready(root, artifact, commit, checks, *, deployed=False, actor=None):
    g, c = lead.info(root), current(root)
    completers = {a['owner'] for a in g['assignments'].values() if a['state'] == 'integrated'}
    if actor is not None and str(Path(actor).resolve()) not in ({g['lead']} | completers):
        raise ValueError('The lead or an agent completing this version presents its integrated candidate.')
    if not c or c['state'] not in ('active', 'corrections', 'review'):
        raise ValueError('There is no current version to present.')
    items = board.items(board.roadmap(root))
    if any(items.get(i, {}).get('state') not in ('done', 'verify') for i in c['items']):
        raise ValueError('Finish and verify every included item before presenting the version.')
    if any(a['item'] in c['items'] and a['state'] != 'integrated'
           for a in g['assignments'].values()):
        raise ValueError('Integrate and test the helper hand-ins before this checkpoint.')
    if not artifact.strip() or not checks.strip():
        raise ValueError('Provide the usable deliverable and the checks that passed.')
    if commit and commit != g.get('integrated'):
        raise ValueError('The candidate must be the recorded tested integration.')
    source = Path(g.get('integration_root') or board.workdir(Path(g['canonical'])))
    if lead.git(source, 'rev-parse', '--is-inside-work-tree', check=False) == 'true' and not commit:
        raise ValueError('Name the exact tested commit for this version.')
    if artifact.startswith(('http://', 'https://')):
        receipt = g.get('deployed_commit') == commit or any(a.get('deployed_commit') == commit for a in g['assignments'].values())
        if not deployed or not receipt:
            raise ValueError('Record deployment of this exact tested commit before offering running behavior for review.')
        with urllib.request.urlopen(artifact, timeout=3) as response:
            if response.status >= 400:
                raise ValueError('The deployed deliverable is unavailable.')
    elif artifact_identity(artifact) is None:
        raise ValueError('The completed readable artifact must exist before review.')
    else:
        artifact = str(Path(artifact).expanduser().resolve())
    evidence = dict(artifact=artifact, artifact_hash=artifact_identity(artifact), commit=commit, checks=checks,
                    deployed=deployed, plan_revision=lead.revision(root))
    ident = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()[:16]
    def change(g):
        for value in g['checkpoints']:
            if value['id'] == c['id']:
                value.update(state='review', candidate=dict(id=ident, **evidence), ready_at=board.now())
                value.pop('stale_told', None)           # presented again: should it go stale, its lead hears anew
    lead.update(root, change, generation=g['generation'])
    return current(root)


def decide(root, candidate, action, *, text='', next_checkpoint=None, source=None):
    with lead.operation_lock(root, 'integration'):
        return _decide(root, candidate, action, text=text, next_checkpoint=next_checkpoint, source=source)


def _decide(root, candidate, action, *, text='', next_checkpoint=None, source=None):
    g, c = lead.info(root), current(root)
    if not c or c['state'] != 'review' or c['candidate']['id'] != candidate:
        raise ValueError('This review is no longer current; inspect the current completed candidate.')
    if action not in ('approve', 'changes'):
        raise ValueError('Approve this candidate or request its corrections explicitly.')
    changed = stale(root, c, g) if action == 'approve' else None    # corrections send it back as it stands
    if changed:                                    # only from a page opened before it changed: it has left the Inbox
        ask_again(root, c, changed)
        raise ValueError(f"Not approved yet: {changed} since this version was shown to you. It has left your Inbox "
                         "until its project shows it again.")
    if next_checkpoint:
        if action != 'approve' or not any(v['id'] == next_checkpoint and v['state'] == 'planned' for v in g['checkpoints']):
            raise ValueError('Choose an explicitly planned next version after approving this one.')
    def change(g):
        # The guarded record comes first: a landing handoff or a new lead leaves the plan untouched.
        if g.get('handoff'):
            raise ValueError('The lead handoff is still landing; decide after it lands.')
        active = next((value for value in g['checkpoints'] if value['id'] == g.get('active_checkpoint')), None)
        if not active or active['state'] != 'review' or active['candidate']['id'] != candidate:
            raise ValueError('The review changed; inspect its current candidate.')
        for value in g['checkpoints']:
            if value['id'] == c['id']:
                value.update(state='accepted' if action == 'approve' else 'corrections', decision=text,
                             decided_at=board.now(), decided_candidate=candidate)
                if action == 'changes':
                    value['run'] += 1
        if action == 'approve':
            g.pop('active_checkpoint', None)
    updated = lead.update(root, change, generation=g['generation'])
    if action == 'approve':
        try:
            approve_plan(root, c, source)  # The person's explicit bundled approval, never a dismissed gate.
        except Exception:
            # The plan could not be committed: put the review back as it was, so the same approval can be retried.
            def restore(g):
                g['checkpoints'] = [deepcopy(c) if value['id'] == c['id'] else value for value in g['checkpoints']]
                g['active_checkpoint'] = c['id']
            lead.update(root, restore)
            raise
    # Keep the decision in the checkpoint history without echoing it to the
    # agent that just recorded it. An outside decision still reaches the lead;
    # only corrections wake it, and the words in it are the person's own.
    if source is None or str(Path(source).resolve()) != updated['lead']:
        # Colony's own sentence is marked as colony's: in a note from the person, an unmarked one reads as their words.
        board.add_note(Path(updated['lead']), None, f"The person {'approved' if action == 'approve' else 'requests corrections to'} "
                       f"{c['outcome']} (candidate {candidate})." + (f" Their words: {text.strip()}" if text.strip() else '')
                       + (' (Colony, not the person: no next version was released, so this checkpoint is where the work '
                          'stops.)' if action == 'approve' and not next_checkpoint else ''),
                       author='person' if text.strip() else 'colony', quiet=action == 'approve')
    if next_checkpoint:
        start(root, next_checkpoint, source=source)
    return updated


def approve_plan(root, c, source):
    path = lead.plan_path(root)
    old_bytes = path.read_bytes()
    files = lead.details(root)                  # the items' details are part of the plan's revision (R143)
    old = old_bytes.decode('utf-8')
    lines = []
    for line in old.splitlines(keepends=True):
        match = board.ITEM.match(line.rstrip('\n'))
        if match and match[2] in c['items'] and match[1] == '?':
            line = line.replace('[?]', '[x]', 1)
        lines.append(line)
    approved = ''.join(lines)
    if approved == old:
        return
    path.write_text(approved, encoding='utf-8')
    if lead.git(path.parent, 'rev-parse', '--is-inside-work-tree', check=False) != 'true':
        return
    try:
        lead.commit_plan(root, 'Approve ' + c['id'] + ' completed version', source=source,
                         before_revision=lead.revision_of(old_bytes, files),
                         expected_revision=lead.revision_of(approved.encode('utf-8'), files))
    except ValueError:
        # A plan left dirty would block integration and the handoff that interrupted it.
        path.write_bytes(old_bytes)
        lead.git(path.parent, 'reset', '-q', '--', 'ROADMAP.md', *files, check=False)
        raise


def pause(root, on, by=None, why=''):
    """The version paused (on) or going again. by: the agent that paused it (its lead, holding it on what it waits
    for), with why; without it the person paused it, from their page."""
    def change(g):
        g['paused'] = on
        g.pop('paused_by', None)
        if on and by:
            g['paused_by'] = dict(by=Path(by).name, why=(why or '').strip())
    return lead.update(root, change)


def ask_again(root, c, changed):
    """Tell the lead, once for each candidate, that its presented version went stale and must be shown again."""
    candidate, lead_root = c['candidate']['id'], []
    def told(g):
        for value in g['checkpoints']:
            if value['id'] == c['id'] and value.get('state') == 'review' and value.get('stale_told') != candidate:
                value['stale_told'] = candidate
                lead_root.append(g['lead'])
    lead.update(root, told)
    if lead_root:
        board.add_note(Path(lead_root[0]), None, f"(Colony, not the person:) {c['outcome']} (candidate {candidate}) has "
                       f"left the person's Inbox: {changed} since you presented it, so approving it would not approve "
                       "what they would see. Present the version again (colony progress --ready) and it returns there.",
                       author='colony')


def waiting(root):
    """The version waiting on the person's sign-off. One whose approval would be refused is not waiting on them: it
    leaves the Inbox until its lead presents it again, and one still valid is left as it is (the person, Nov 25)."""
    c = current(root)
    if not c or c['state'] != 'review':
        return []
    changed = stale(root, c)
    if changed:
        ask_again(root, c, changed)
        return []
    return [dict(kind='checkpoint', key='checkpoint:' + c['id'] + ':' + c['candidate']['id'], checkpoint=c,
                 summary='has a completed version ready: ' + c['outcome'])]



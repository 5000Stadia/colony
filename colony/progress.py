"""Bounded completed versions, and the person's review of one that holds an item theirs to try."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import urllib.request

from . import board, builds, lead, providers

LATER = re.compile(r'\blater\b', re.I)
REVIEW_ID_PREFIX = 'v2-'

LEAD_HANDOFF = ('Before finishing this goal, present the verified version with colony progress --ready. '
                'If approved work can proceed, select or define its next checkpoint, run colony progress --start ID, '
                'and confirm it is current. Colony sets the next goal. If the person paused the work, wait for their '
                'resume. If you paused for a result, check it when it arrives. During review, only independent work '
                'already approved to run during review can proceed. If nothing can start, record what you are '
                'waiting for or that the approved work is finished.')


def current(root):
    g = lead.read_group(root) or {}
    return next((board.plain_copy(c) for c in g.get('checkpoints', []) if c['id'] == g.get('active_checkpoint')), None)


def reviews(root):
    """The versions waiting on the person's review, the one in the active slot and any set aside: the next version may
    start while one waits, its card staying as it is (the person, Nov 27; their words in roadmap/R200.words.md)."""
    g = lead.read_group(root) or {}
    return [board.plain_copy(c) for c in g.get('checkpoints', []) if c['state'] == 'review']


def under_way(root):
    """The version being built now, apart from one only waiting on the person's review: None where there is none."""
    c = current(root)
    return c if c and c['state'] in ('active', 'corrections') else None


def unscheduled(root, *, include_unnumbered=True):
    """Items no default version takes: under a heading that is no M-numbered milestone, or one named Later."""
    path, out, section, sub = lead.plan_path(root), set(), '', ''
    for line in (path.read_text() if path.exists() else '').splitlines():
        if line.startswith('## '):
            section, sub = line, ''
        elif line.startswith('###'):
            sub = line
        elif (m := board.ITEM.match(line)) and (LATER.search(section + sub) or
                                                (include_unnumbered and not board.MILESTONE.match(section))):
            out.add(m[2])
    return out


def define(root, milestone, outcome, definition, check='', *, items=None, mode=None, words='', actor=None):
    g = lead.require_lead(root, actor)
    m = next((m for m in board.roadmap(root)['milestones'] if m['id'] == milestone), None)
    if not m or LATER.search(m['title'] or m['id']):
        raise ValueError('Choose an authorized milestone; Later does not start automatically.')
    if not items and not re.fullmatch(r'M\d+(?:\.\d+)?', milestone):
        raise ValueError('Only an M-numbered milestone supplies its items by default; name them with --items.')
    unfinished = [i['id'] for i in m['items'] if i['state'] != 'done']
    selected = list(items) if items else [i for i in unfinished if i not in unscheduled(root)]
    running = under_way(root)
    if items and running and running['milestone'] == milestone and set(running['items']) < set(selected):
        # items added keep what done means for it unless restated: a lead adding one found it had to restate both
        outcome, definition = outcome.strip() or running['outcome'], definition.strip() or running['definition']
        check = check.strip() or running.get('check', '')
        if mode not in (None, 'approval', 'check-in'):
            raise ValueError('Name the completed form, its definition of done and approval/check-in mode.')
        return widen(root, g, running, selected, m, outcome, definition, check, mode or running['mode'], words)
    if not outcome.strip() or not definition.strip() or mode not in (None, 'approval', 'check-in'):
        raise ValueError('Name the completed form, its definition of done and approval/check-in mode.')
    ident = milestone + (('-' + '-'.join(selected)) if items else '')
    old = next((c for c in g['checkpoints'] if c['id'] == ident), None)
    if old and old['state'] in ('active', 'corrections'):
        finished = {i['id'] for i in m['items'] if i['state'] == 'done'}
        # how it is settled stays as it was unless named: restating what done means is no change of that
        return restate(root, g, old, selected, finished, outcome, definition, check, mode or old['mode'], words)
    if old and old['state'] not in ('planned', 'accepted'):     # in review: a decision put to the person
        raise ValueError('This version waits on the person\'s review: it is settled there (approved, or sent back for '
                         'corrections) before what done means for it changes.')
    if not selected or not set(selected) <= set(unfinished):
        raise ValueError('The checkpoint must include unfinished items in that milestone.')
    checkpoint = dict(id=ident, milestone=milestone, outcome=outcome.strip(), definition=definition.strip(),
                      check=check.strip(), items=selected, mode=mode or 'approval', words=words.strip(), assumed=not bool(words.strip()),
                      state='planned', run=0, at=board.now())
    def change(g):
        g['checkpoints'] = [c for c in g['checkpoints'] if c['id'] != ident] + [checkpoint]
    lead.update(root, change, generation=g['generation'])
    return checkpoint


def restate(root, g, old, selected, finished, outcome, definition, check, mode, words):
    """What done means for a version under way, restated in place: only as the person decided, while it is paused, and
    with its items as they are, so an agent never moves its own goal mid-run. The earlier definition is kept under
    `restated`. A person who changed what done means for a running version had no way to say so short of presenting
    a version that did not exist, so its goal and their board kept the definition they had replaced."""
    # an item of it finished since is still in it; one added to the milestone, or moved out unfinished, moves its boundary
    same = not set(selected) - set(old['items']) and set(old['items']) - set(selected) <= finished
    if not (g.get('paused') and words.strip() and same):
        raise ValueError(f"{old['id']} is under way. To restate what done means for it, as the person decided: pause it "
                         "(colony progress --pause), give their words with --words, and keep its items ("
                         + ', '.join(old['items']) + "). Its boundary does not move while it runs: to change that, "
                         "present it (colony progress --ready) and plan another version, or, where the person asks for "
                         "more at once, add approved items of its milestone with --items (its own and the new) and "
                         "their words with --words.")
    def change(g):
        value = next((c for c in g['checkpoints'] if c['id'] == old['id']), None)
        if not g.get('paused') or not value or value['state'] not in ('active', 'corrections'):
            raise ValueError('The version changed or resumed meanwhile; read it again before restating it.')
        value.setdefault('restated', []).append(dict(
            outcome=value['outcome'], definition=value['definition'], check=value.get('check', ''),
            words=value.get('words', ''), replaced_at=board.now()))
        value.update(outcome=outcome.strip(), definition=definition.strip(), check=check.strip(), words=words.strip(),
                     assumed=False, mode=mode)
    g = lead.update(root, change, generation=g['generation'])
    return next(c for c in g['checkpoints'] if c['id'] == old['id'])


def widen(root, g, old, selected, m, outcome, definition, check, mode, words):
    """Approved items of its milestone added to the version under way, in the person's words, paused or not: their
    direction to take on more at once. Dec 9: a lead told to run more items side by side to use a week before its reset
    could not, its version's items fixed until it closed. Never the agent's own choice: without their words it is
    refused, and an item done, on hold or outside the milestone stays out. What it was is kept under `restated`."""
    if not words.strip():
        raise ValueError(f"Items join {old['id']} only as the person decided: give their words with --words.")
    plan = {i['id']: i for i in m['items']}
    added = [i for i in selected if i not in old['items']]
    bad = [i for i in added if i not in plan or plan[i]['state'] == 'done' or plan[i].get('held')]
    if bad:
        raise ValueError(f"{', '.join(bad)} can't join {old['id']}: only unfinished items of {m['id']} that aren't on "
                         "hold.")
    def change(g):
        value = next((c for c in g['checkpoints'] if c['id'] == old['id']), None)
        if not value or g.get('active_checkpoint') != old['id'] or value['state'] not in ('active', 'corrections'):
            raise ValueError('The version changed meanwhile; read it again before adding to it.')
        value.setdefault('restated', []).append(dict(
            outcome=value['outcome'], definition=value['definition'], check=value.get('check', ''),
            words=value.get('words', ''), items=list(value['items']), replaced_at=board.now()))
        value.update(items=value['items'] + [i for i in added if i not in value['items']], outcome=outcome.strip(),
                     definition=definition.strip(), check=check.strip(), words=words.strip(), assumed=False, mode=mode)
    g = lead.update(root, change, generation=g['generation'])
    return next(c for c in g['checkpoints'] if c['id'] == old['id'])


def start(root, checkpoint, *, actor=None, source=None):
    g = lead.require_lead(root, actor)
    value = next((c for c in g['checkpoints'] if c['id'] == checkpoint), None)
    if not value or value['state'] not in ('planned', 'corrections'):
        raise ValueError('Choose a planned version, or one sent back for corrections.')
    active = current(root)
    # one waiting on the person's review is set aside, its card as it was; only one being built holds the next back
    if active and active['id'] != checkpoint and active['state'] not in ('accepted', 'review'):
        raise ValueError('The version under way must be presented (colony progress --ready) before another starts.')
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
                       + '. Items at [?] need the person’s review (--ask gives what their Approve answers). '
                       + LEAD_HANDOFF, author='colony')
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
    prefix = f"Colony {g['id']} generation {g['generation']} {c['id']} run {c['run']}: "
    boundary = f"Work only on {', '.join(scope)}."
    guidance = (coordination + 'Items at [?] need human review. Respect open decisions and usage resets. '
            # Nov 27: a lead waiting on mail was handed this message at each idle, a full turn each time
            'Waiting on news (mail, a reading, another’s step)? colony progress --pause --text "on what" holds this message; '
            '--resume when it comes. '
            'Later waits for the person’s direction. ' + LEAD_HANDOFF)
    full = prefix + f"{c['outcome']}. Done means: {c['definition']}. " + boundary + guidance
    limit = providers.of(Path(member)).goal_limit
    if not limit or len(full) <= limit:
        return full
    # Keep the complete checkpoint on the board. A restatement must still change the native objective.
    revision = hashlib.sha256(full.encode()).hexdigest()[:12]
    reference = f"Read the current checkpoint in colony progress before working (revision {revision}). "
    for detail in (f"Done means: {c['definition']}. ", f"{c['outcome']}. ", ""):
        compact = prefix + reference + detail + boundary + guidance
        if len(compact) <= limit:
            return compact
    return (f"Colony {g['id']} generation {g['generation']} run {c['run']}: " + reference
            + "Work only on its listed items. Follow the full outcome and definition there." + guidance)


def dependency_warnings(root, checkpoint):
    """Recognized tags have already been stripped from the item text. Never guess dependencies from prose."""
    items = board.items(board.roadmap(root))
    warnings = []
    for key in checkpoint['items']:
        item = items.get(key)
        if item and item['state'] in ('todo', 'doing') and re.search(r'\(after\s+R\d+\b', item['text'], re.I):
            deps = board.predecessors(item)
            source = 'named' if item['links'] else 'by list order'
            actual = f"{', '.join(deps)} ({source})" if deps else 'none'
            warnings.append(f"{key}: unparsed (after …) tag. Use (after R1, R2) with prose outside. "
                            f"Effective predecessors: {actual}.")
    return warnings


def hold(root, member, *, include_refresh=True):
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
    from . import context, throttle, usage
    if member in usage.paused():
        return 'usage pause'
    if throttle.reason(member):
        return 'Throttle'
    if include_refresh and context.refreshing(member):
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
    if all(item['held'] for item in remaining):
        said = '; '.join(f"{item['id']}: {board.short(line, 90)}" for item in remaining
                         if (line := board.hold_line(item['text'] + '\n' + item['desc'], board.item_details(root, item['id']))))
        return 'roadmap work is on hold' + (f' ({said})' if said else '')
    waits = []
    for item in remaining:
        if item['held']:
            continue
        if pending := board.unfinished_predecessors(item, items):
            reason = '' if item['links'] else ' by list order'
            waits.append(f"{item['id']} waits for {', '.join(pending)}{reason}")
            continue
        if str(lead.owner(root, item['id'])) != member:
            assigned = g['assignments'].get(item['id'])
            if not assigned or assigned['state'] == 'integrated':
                return None  # The lead can engage/start its helper, without doing the helper's item.
            waits.append(f"{item['id']} waits for its assigned helper")
            continue
        return None
    return '; '.join(waits)


def held_items(root):
    c = current(root)
    held = set(c['items']) if c and c['state'] in ('active', 'corrections', 'review') else set()
    return held.union(*(set(v['items']) for v in reviews(root)))


def artifact_path(artifact, root=None):
    """A presented file, found from anywhere: one named relative to its project resolves there, where the board runs
    in its own folder (Nov 25: a version presented as print/out/x.pdf read as missing to every approval)."""
    path = Path(artifact).expanduser()
    return path if path.is_absolute() or root is None else board.workdir(Path(root)) / path


def artifact_identity(artifact, root=None):
    if ref := builds.REF.fullmatch(artifact):
        return ref[1] if builds.manifest(ref[1]) else None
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
    # set aside for the next version, it is built on by design: its review stands as it was shown (Nov 27)
    aside = g.get('active_checkpoint') != c['id']
    if not aside and (evidence['commit'] != g.get('integrated', '') or deployed):
        return 'newer work was built on top of it'
    items = board.items(board.roadmap(root))
    reopened = [i for i in c['items'] if items.get(i, {}).get('state') not in ('done', 'verify')]
    if reopened:
        return ', '.join(reopened) + (' is' if len(reopened) == 1 else ' are') + ' no longer finished in the plan'
    return None


def ready(root, artifact, commit, checks, *, deployed=False, actor=None, ask='', version=None):
    """Present the current version's integrated candidate, or `version`, one set aside in review, again. `ask`: what
    the person's Approve answers (R199), one question, its card's last line; needed only where the version waits on
    them."""
    g = lead.info(root)
    c = next((v for v in reviews(root) if v['id'] == version), None) if version else current(root)
    completers = {a['owner'] for a in g['assignments'].values() if a['state'] == 'integrated'}
    if actor is not None and str(Path(actor).resolve()) not in ({g['lead']} | completers):
        raise ValueError('The lead or an agent completing this version presents its integrated candidate.')
    if not c or c['state'] not in ('active', 'corrections', 'review'):
        raise ValueError('There is no current version to present.')
    items = board.items(board.roadmap(root))
    unfinished = [i for i in c['items'] if items.get(i, {}).get('state') not in ('done', 'verify')]
    if unfinished:
        raise ValueError('Finish and verify every included item before presenting the version. '
                         'Still missing [x] or [?] in the roadmap: ' + ', '.join(unfinished) + '.')
    if any(a['item'] in c['items'] and a['state'] != 'integrated'
           for a in g['assignments'].values()):
        raise ValueError('Integrate and test the helper hand-ins before this checkpoint.')
    if not artifact.strip() or not checks.strip():
        raise ValueError('Provide the usable deliverable and the checks that passed.')
    source = lead.source_of(g)
    fixed = builds.REF.fullmatch(artifact)
    url = artifact.startswith(('http://', 'https://'))
    if commit and re.fullmatch(r'[0-9a-fA-F]{4,63}', commit) and commit != g.get('integrated'):
        # Disambiguate against git's objects, including commits other than the one on record.
        matches = lead.git(source, 'rev-parse', '--disambiguate=' + commit.lower(), check=False).splitlines()
        if len(matches) > 1:
            raise ValueError('That abbreviated commit is ambiguous. Use the full tested commit ID.')
        if len(matches) == 1:
            if lead.git(source, 'cat-file', '-t', matches[0], check=False) != 'commit':
                raise ValueError('That object is not a commit. Use the full tested commit ID.')
            commit = matches[0]
        elif len(commit) < 40:
            raise ValueError('No commit matches that abbreviation in the integration checkout. Use the full tested commit ID.')
    # one set aside is shown again with its own commit: the version built since has integrated on top of it
    own = {c['candidate']['commit']} | {r['commit'] for r in g.get('integrations', []) if r['item'] in c['items']} \
        if g.get('active_checkpoint') != c['id'] and c.get('candidate') else set()
    by_lead = actor is None or str(Path(actor).resolve()) == g['lead']
    helpers = [i for i in c['items'] if str(lead.owner(root, i)) != g['lead']]
    if commit and commit != g.get('integrated') and commit not in own:
        refusal = f"The candidate must be the recorded tested integration ({g.get('integrated') or 'none yet'}). "
        if helpers or not by_lead:
            item = helpers[0] if len(helpers) == 1 else c['items'][0] if len(c['items']) == 1 and not by_lead else 'R#'
            raise ValueError(refusal + f"For a helper's item use colony item {item} --start, then --handback, then "
                             """--integrate "test command" (run without a shell: sh -c '...' for two steps).""")
        head = lead.git(source, 'rev-parse', 'HEAD', check=False)
        if commit != head:
            message = (refusal + f'The integration checkout at {source} has HEAD {head or "unavailable"}. '
                       'Only its clean, tested HEAD can be recorded as a new integration.')
            if not (deployed or url or fixed):
                message += (' For a report about separate work, pin the reviewed commit in the report, commit and '
                            'check the report in the integration checkout, then use colony progress --ready FILE '
                            '--commit REPORT_COMMIT --checks "what passed" without --deployed.')
            raise ValueError(message)
        # The lead's own tested HEAD is recorded here (Dec 9 cleaning reading, gate g0510370f).
        lead.tested(root, commit, checks, actor=actor)
        g = lead.info(root)
        if commit != g.get('integrated'):
            raise ValueError('The tested integration changed during presentation. Check it again.')
    if lead.git(source, 'rev-parse', '--is-inside-work-tree', check=False) == 'true' and not commit:
        raise ValueError('Name the exact tested commit for this version.')
    if fixed:
        meta = builds.manifest(fixed[1])
        if not meta or meta['project'] != g['id'] or meta['commit'] != commit:
            raise ValueError('Use an intact review build from this project and this exact commit.')
    if url and not deployed:
        raise ValueError('Add --deployed: it says the URL runs this exact tested commit.')
    if deployed:
        # A file can say it too (a local review linking a deployed board): its receipt is recorded the same way, as
        # stale() reads it for either (Dec 16, dev report: a file with --deployed went stale the moment it was shown)
        receipt = g.get('deployed_commit') == commit or any(a.get('deployed_commit') == commit for a in g['assignments'].values())
        if not receipt and by_lead and commit == g.get('integrated'):
            lead.deployed(root, actor=actor)          # --deployed says what colony lead --deployed records (as above)
            receipt = True
        if not receipt:
            if commit != g.get('integrated') and commit != lead.git(source, 'rev-parse', 'HEAD', check=False):
                raise ValueError('This earlier version has no deployment receipt for that commit. '
                                 'Use a verified local artifact without --deployed for a non-deployed review.')
            how = ('colony lead --deployed' if commit == g.get('integrated') else
                   f'colony lead --tested {commit} --checks "what passed" --deployed')
            raise ValueError(f'Record that this exact tested commit is what is deployed, before offering it for '
                             f'review: {how}')
    if url:
        with urllib.request.urlopen(artifact, timeout=3) as response:
            if response.status >= 400:
                raise ValueError('The deployed deliverable is unavailable.')
    elif not fixed:
        if artifact_identity(artifact) is None:
            raise ValueError('The completed readable artifact must exist before review.')
        artifact = str(Path(artifact).expanduser().resolve())
    evidence = dict(artifact=artifact, artifact_hash=fixed[1] if fixed else artifact_identity(artifact), commit=commit, checks=checks,
                    deployed=deployed, plan_revision=lead.revision(root))
    # (R198) what the agent's own checks settle needs no sign-off (guides/roadmap.md): a version with no item at [?] is
    # accepted on its checks, and the roadmap carries on (R197). One the person sent back, or already shown them, stays
    # theirs to answer. Nov 26: a working feature, its every check passed, held its project idle for the person's OK.
    settled = c['state'] == 'active' and not c.get('decided_at') and not any(
        items.get(i, {}).get('state') == 'verify' for i in c['items'])
    if not settled:                     # it waits on the person: for the reason it needs them, in one question
        try:
            ask = board.one_question(ask, 'Its --ask')
        except ValueError as err:
            raise ValueError(f'{err} This version waits on the person, so give --ask "the question": what their '
                             'Approve answers, as in "Does each plant\'s page show when it is next due?"') from None
    # Dec 10: two versions sharing evidence used the same card ID, and editing the question kept old approvals valid.
    # Distinguish the new IDs so an older card cannot settle a review it did not uniquely identify.
    shown = dict(evidence, checkpoint=c['id'], run=c['run'], ask=ask)
    ident = REVIEW_ID_PREFIX + hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:16]
    def change(g):
        for value in g['checkpoints']:
            if value['id'] == c['id']:
                value.update(state='review', candidate=dict(id=ident, **evidence, **({'ask': ask} if ask else {})),
                             ready_at=board.now())
                value.pop('stale_told', None)           # presented again: should it go stale, its lead hears anew
                if settled:
                    value.update(state='accepted', settled='own checks', decided_at=value['ready_at'],
                                 decided_candidate=ident)
        if settled:
            g.pop('active_checkpoint', None)
    g = lead.update(root, change, generation=g['generation'])
    return next(v for v in g['checkpoints'] if v['id'] == c['id'])


def decide(root, candidate, action, *, text='', next_checkpoint=None, source=None, low=False):
    with lead.operation_lock(root, 'integration'):
        return _decide(root, candidate, action, text=text, next_checkpoint=next_checkpoint, source=source, low=low)


# What follows an approval that starts no version planned for it (the person, Nov 26: the work toward the vision goes on
# by itself, so a project never stops where they didn't mean it to; their words in roadmap/R197.words.md, private).
CARRY_ON = ('the roadmap toward the vision is the standing goal, so carry on: plan the next version from its approved '
            'work (colony progress --define, then --start) and build it. If no approved work is left, ask the person '
            'what comes next.')
STOPPED = ('the person chose to pause after this version, so the project is paused here until they resume it or '
           'say what comes next.')
PAUSE = 'pause'                                 # the review's "after approval" choice that stops the work
TAKEN_BACK = (' This takes back their approval: mark again, in ROADMAP.md, the items it had marked done that are still '
              'theirs to judge ([?]).')
ONWARD = 'the version under way carries on.'
SETTLED = ('your own checks settled every item in this version (none is at [?]), so it is accepted and nothing waits '
           'on the person; ' + CARRY_ON)


def review_handoff(root):
    message = "This version is waiting for the person's review."
    if any(c['state'] == 'planned' for c in lead.info(root)['checkpoints']):
        message += " If another planned version is already approved to run during review, start it with colony progress --start ID."
    return message


def _decide(root, candidate, action, *, text='', next_checkpoint=None, source=None, low=False):
    if action == 'changes':
        next_checkpoint = None      # the form's choice is "After approval": chosen, then corrections, it paused the project
    stop = next_checkpoint == PAUSE
    next_checkpoint = None if stop else next_checkpoint
    g = lead.info(root)
    # a card shown before Dec 10 carries an id from its evidence alone: it still settles its version where it is the
    # only one waiting with that id (one card then, on a held project), never where two versions share it
    match = [v for v in g['checkpoints'] if v['state'] == 'review' and v['candidate']['id'] == candidate]
    c = match[0] if len(match) == 1 or candidate.startswith(REVIEW_ID_PREFIX) and match else None
    # Dec 26, dev report: an Approve tapped by mistake couldn't be taken back. Their corrections reopen a version they
    # approved; one settled on its own checks was never theirs to take back.
    taken_back = None if c or action != 'changes' or not candidate.startswith(REVIEW_ID_PREFIX) else next(
        (v for v in g['checkpoints'] if v['state'] == 'accepted' and not v.get('settled')
         and v.get('decided_candidate') == candidate), None)
    c = c or taken_back
    if not c:
        raise ValueError('This review is no longer current; inspect the current completed candidate.')
    building = under_way(root)                      # another version, started while this one waited on the person
    building = building if building and building['id'] != c['id'] else None
    was_active = g.get('active_checkpoint') == c['id']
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
        if building:
            raise ValueError(f"{building['outcome']} is under way; it carries on after this approval.")
    def change(g):
        # The guarded record comes first: a landing handoff or a new lead leaves the plan untouched.
        if g.get('handoff'):
            raise ValueError('The lead handoff is still landing; decide after it lands.')
        value = next((v for v in g['checkpoints'] if v['id'] == c['id']), None)
        if not value or value['state'] != c['state'] or value['candidate']['id'] != candidate:
            raise ValueError('The review changed; inspect its current candidate.')
        value.update(state='accepted' if action == 'approve' else 'corrections', decision=text,
                     decided_at=board.now(), decided_candidate=candidate)
        if action == 'changes':
            value['run'] += 1
        active = next((v for v in g['checkpoints'] if v['id'] == g.get('active_checkpoint')), None)
        if action == 'approve' and g.get('active_checkpoint') == c['id']:
            g.pop('active_checkpoint', None)
        elif action == 'changes' and (not active or active['state'] in ('accepted', 'review')) and active is not value:
            g['active_checkpoint'] = c['id']         # nothing else under way: its corrections go on at once, as before
    updated = lead.update(root, change, generation=g['generation'])
    marked = []
    if action == 'approve':
        try:
            marked = mark_plan(root, c['items'], '?', 'x', 'Approve ' + c['id'] + ' completed version', source)  # The person's explicit bundled approval, never a dismissed gate.
        except Exception:
            # The plan could not be committed: put the review back as it was, so the same approval can be retried.
            def restore(g):
                g['checkpoints'] = [deepcopy(c) if value['id'] == c['id'] else value for value in g['checkpoints']]
                if was_active:
                    g['active_checkpoint'] = c['id']
            lead.update(root, restore)
            raise
    # Keep the decision in the checkpoint history without echoing it to the
    # agent that just recorded it. An outside decision still reaches the lead,
    # and the words in it are the person's own; an approval that leaves the way on to the lead wakes it.
    note = None
    if source is None or str(Path(source).resolve()) != updated['lead']:
        # Colony's own sentence is marked as colony's: in a note from the person, an unmarked one reads as their words.
        after = (('' if not building else f"{building['outcome']} is under way, so these corrections start once it is "
                  f"presented: colony progress --start {c['id']}.") + (TAKEN_BACK if taken_back else '') if action != 'approve' else
                 '' if next_checkpoint else STOPPED if stop else ONWARD if building else CARRY_ON)
        asked = (c.get('candidate') or {}).get('ask')     # (R199) the question their answer settles, in the record
        note = board.add_note(Path(updated['lead']), None, f"The person {'approved' if action == 'approve' else 'requests corrections to'} "
                       f"{c['outcome']} (candidate {candidate}" + (f"; asked: {asked}" if asked else '') + ")."
                       + (f" Their words: {text.strip()}" if text.strip() else '')
                       + (f" (Colony, not the person: {after})" if after else ''),
                       author='person' if text.strip() else 'colony', quiet=action == 'approve' and (stop or bool(next_checkpoint)),
                       kind='checkpoint-decision', low=low)
    paused = None
    if stop:
        # the person's own pause of the project, with Resume on its every tab: the idle carry-on wake honours it, where
        # a pause said only in a note was overridden ten minutes later (carryon.py)
        if board.pause_project(Path(updated['lead']), by='person') == 'paused':
            paused = (board.paused(updated['lead']) or {}).get('at')
    if action == 'approve' and note:
        # what this approval changed, so the person's Undo puts back exactly that (R376)
        approval = dict(note=note['id'], lead=updated['lead'], items=marked, active=was_active, paused=paused,
                        was={k: c[k] for k in DECIDED if k in c})
        def record(g):
            for value in g['checkpoints']:
                if value['id'] == c['id'] and value.get('decided_candidate') == candidate:
                    value['approval'] = approval
        updated = lead.update(root, record)
    if next_checkpoint:
        start(root, next_checkpoint, source=source)
    return updated


DECIDED = ('decision', 'decided_at', 'decided_candidate')


def take_back(root, candidate):
    """The person's Undo on Approve version (R376): it waits on their review again with the same candidate, and what
    the approval changed, and only that, is put back. A version started since carries on. A second tap finds it in
    review and does nothing."""
    with lead.operation_lock(root, 'integration'):
        g = lead.info(root)
        if any(v['state'] == 'review' and v['candidate']['id'] == candidate for v in g['checkpoints']):
            return
        c = next((v for v in g['checkpoints'] if v['state'] == 'accepted' and v.get('approval')
                  and v.get('decided_candidate') == candidate), None)
        if not c or board.undo_over(c['decided_at']):
            raise ValueError(board.UNDO_OVER)
        done = c['approval']
        def change(g):
            if g.get('handoff'):
                raise ValueError('The lead handoff is still landing; undo this after it lands.')
            value = next((v for v in g['checkpoints'] if v['id'] == c['id']), None)
            if value != c:
                raise ValueError(board.UNDO_OVER)
            for key in (*DECIDED, 'approval'):
                value.pop(key, None)
            value.update(done['was'], state='review')
            # back in the active slot only as it was shown: with newer work integrated, it stands set aside (stale)
            if done['active'] and not g.get('active_checkpoint') and g.get('integrated', '') == c['candidate']['commit']:
                g['active_checkpoint'] = c['id']
        lead.update(root, change, generation=g['generation'])
        try:
            mark_plan(root, done['items'], 'x', '?', 'Take back approval of ' + c['id'], None)
        except Exception:
            def restore(g):                     # the plan could not be committed: approved still, to be tried again
                g['checkpoints'] = [deepcopy(c) if v['id'] == c['id'] else v for v in g['checkpoints']]
                if g.get('active_checkpoint') == c['id']:
                    g.pop('active_checkpoint')
            lead.update(root, restore)
            raise
        items = ', '.join(done['items'])
        board.take_back_notes(Path(done['lead']), [done['note']], f"(Colony, not the person:) The person took back their "
                              f"approval of {c['outcome']} (candidate {candidate}). It waits for their review again, "
                              "unchanged" + (f"; at [?] again: {items}" if items else '') + ". Stop, and put right what you "
                              "began on that approval." + (' ' + ONWARD.capitalize() if under_way(root) else ''))
        if done['paused'] and (board.paused(done['lead']) or {}).get('at') == done['paused']:
            board.resume_project(Path(done['lead']))


def mark_plan(root, ids, was, mark, message, source):
    """Those of these items marked `was` in the plan marked `mark` instead, and the plan committed: the ones changed."""
    path = lead.plan_path(root)
    old_bytes = path.read_bytes()
    files = lead.details(root)                  # the items' details are part of the plan's revision (R143)
    old = old_bytes.decode('utf-8')
    lines, changed = [], []
    for line in old.splitlines(keepends=True):
        match = board.ITEM.match(line.rstrip('\n'))
        if match and match[2] in ids and match[1] == was:
            line = line.replace(f'[{was}]', f'[{mark}]', 1)
            changed.append(match[2])
        lines.append(line)
    if not changed:
        return []
    marked = ''.join(lines)
    path.write_text(marked, encoding='utf-8')
    if lead.git(path.parent, 'rev-parse', '--is-inside-work-tree', check=False) != 'true':
        return changed
    try:
        lead.commit_plan(root, message, source=source,
                         before_revision=lead.revision_of(old_bytes, files),
                         expected_revision=lead.revision_of(marked.encode('utf-8'), files))
    except ValueError:
        # A plan left dirty would block integration and the handoff that interrupted it.
        path.write_bytes(old_bytes)
        lead.git(path.parent, 'reset', '-q', '--', 'ROADMAP.md', *files, check=False)
        raise
    return changed


def pause(root, on, by=None, why=''):
    """The version paused (on) or going again. by: the agent that paused it (its lead, holding it on what it waits
    for), with why; without it the person paused it, from their page."""
    def change(g):
        if on and by and g.get('paused') and not g.get('paused_by'):
            return  # A lead's wait cannot replace the person's pause.
        g['paused'] = on
        g.pop('paused_by', None)
        if on and by:
            g['paused_by'] = dict(by=Path(by).name, why=(why or '').strip())
    return lead.update(root, change)


def pause_advice(root, group, checkpoint):
    """A lead's wait parks the entire checkpoint. Show alternatives only when its last work is held."""
    from . import carryon, work
    me = str(Path(root).resolve())
    goal = group['goals'].get(me, {})
    if (not checkpoint or checkpoint['state'] != 'active' or group['lead'] != me or group.get('handoff')
            or not group.get('paused_by') or not group.get('paused')
            or any(goal.get(k) for k in ('manual_stop', 'native_stop', 'foreign', 'pending'))
            or work.held(root) or board.fenced(root) or board.asks(root)):
        return
    milestone, scope = checkpoint['milestone'], checkpoint['items']
    items = {i['id']: i for m in board.roadmap(root)['milestones'] if m['id'] == milestone for i in m['items']}
    remaining = [items.get(i) for i in scope if items.get(i, {}).get('state') != 'done']
    if not remaining or not all(i and i['state'] in ('todo', 'doing') and i['held'] for i in remaining):
        return
    excluded = held_items(root) | work.of(root).helper_items
    candidates = [i for i in carryon.startable(root) if i in items and i not in excluded]
    if candidates:
        return (f"Paused the whole checkpoint. {len(candidates)} other {milestone} candidates to check "
                f"({', '.join(candidates[:6])}{', …' if len(candidates) > 6 else ''}). "
                "Only if independent and the person already approved adding work, use "
                f"colony progress --define {milestone} --items {','.join(scope)},NEW --words \"their direction\". "
                "Keep existing item holds. Resume only your own wait with colony progress --resume. "
                "Otherwise stay paused and record why.")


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
                       "what they would see. Present the version again (colony progress --ready"
                       + ('' if lead.info(root).get('active_checkpoint') == c['id'] else f" ... --version {c['id']}")
                       + ") and it returns there.",
                       author='colony')


def waiting(root):
    """The versions waiting on the person's sign-off, one set aside for the next as well. One whose approval would be
    refused is not waiting on them: it leaves the Inbox until its lead presents it again, and one still valid is left
    as it is (the person, Nov 25)."""
    out = []
    for c in reviews(root):
        changed = stale(root, c)
        if changed:
            ask_again(root, c, changed)
            continue
        out.append(dict(kind='checkpoint', key='checkpoint:' + c['id'] + ':' + c['candidate']['id'], checkpoint=c,
                        summary='has a completed version ready: ' + c['outcome']))
    return out



"""Rolling context, within the same provider conversation. No transcript rewrites."""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from . import board, console, history, providers, work
from .codex_transfer import atomic_json
from .jsonfiles import read_json as read

SOFT = .60
TAIL_EXCHANGES = 4
TAIL_BUDGET = 5_000  # UTF-8 bytes are a conservative token upper bound for text
OPEN_BUDGET = CLOSED_BUDGET = 2_500
OPEN_HEADING = "Still open, in the agent's words:"
CLOSED_HEADING = "Topics closed in this conversation, in the agent's words:"
CARRY_BUDGET = OPEN_BUDGET + CLOSED_BUDGET
MOVE_CARRY_BUDGET = 3_000
CARRY_SLACK = 600      # a tagged carry-over can run a little long; any overrun comes out of the tail's room
OUTPUT_BUDGET = 9_000
RESTORATION_OVERHEAD = 1_000  # room for the restoration's framing and source details
TIMEOUT = 15 * 60
COOLDOWN = 3600
# R230: a refresh due while a turn runs stays recorded through it, so continuation is held as the turn ends (Codex's
# goal began the next turn within 1-3 seconds of the last, before the watcher looked). One whose turn never seems to
# end (a transcript that missed its end) stops holding after this long, and the size's refresh waits COOLDOWN.
TURN_WAIT = 3600
LIVE = ('due', 'requested', 'ready', 'compacting', 'prepared', 'emitted', 'unknown', 'moved')
TRANSCRIPT_VERSION = 7
# R144: the agent closes a topic when it ends (colony topic-closed). Below the floor a closed topic's detail costs
# little to keep, and clearing it costs about what it saves (measured Nov 25: a refreshed conversation starts at 63-77k,
# and is written back to the cache at twice the price); the conversation is reminded once as it passes each reminder
# size, never every turn.
FLOOR = 150_000
REMIND = (150_000, 300_000)
# R193: a conversation quiet for most of its program's cache life is refreshed while the cache still holds it, so the
# wake that ends the quiet writes a small conversation back to the cache, not a large one (a refreshed one starts at
# 63-77k; measured on a week of every lead's transcripts, Nov 25). Its share of the cache life, and the size below
# which a refresh saves too little to lose any detail for.
QUIET = (50 / 60, 57 / 60)
QUIET_FLOOR = 120_000
MOVE_REFRESH_WITHIN = 2 * 3600
# PROVIDER: Claude Code's /compact takes instructions for its summary; Codex's compaction takes none.
FOCUS = ('Keep what the open work needs; a closed topic leaves only its conclusion. Keep what the person and you meant, '
         'their exact words only where those matter, and whose idea each was; open questions stay open, never agreed. '
         'Keep the paths of files, pictures and pages still in use, and what each is for.')
_cache = {}
_breaks = {}
_quiet_windows = {}
_quiet_errors = {}


def file(root, name='context.json'):
    return Path(root) / '.board' / name


@contextmanager
def locked(root):
    file(root).parent.mkdir(parents=True, exist_ok=True)
    with file(root, 'context.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def program(root):
    return providers.of(root)


def seat(root):
    return console.session_name(root)


def in_project(root, payload=None):
    """Inherited console markers cannot make a scratch session part of this project. Its own folders count wherever
    the agent has changed folder to inside them (a subfolder that is its own repository, say), but not a folder of
    another project nested inside it: colony's own projects/ lie in colony's."""
    from . import lead
    try:
        folder = Path((payload or {}).get('cwd') or Path.cwd()).resolve()
        allowed = [path.resolve() for path in (board.workdir(root), *lead.workspaces(root))]
        if folder in allowed:
            return True
        homes = [path for path in allowed if path in folder.parents]
        if not homes:
            return False
        home = max(homes, key=lambda path: len(path.parts))
        others = {Path(str(p)).resolve() for p in board.projects(adopt=False)} - set(allowed)
        return not any(o == folder or (o in folder.parents and home in o.parents) for o in others)
    except (OSError, TypeError, ValueError):
        return False


def scoped(root, key, payload):
    if not in_project(root, payload):
        return False
    if os.environ.get('COLONY_CONSOLE') != seat(root) or providers.PROVIDERS.get(key) is not program(root):
        return False
    if payload.get('subagent') or payload.get('agent_id') or '/subagents/' in payload.get('transcript_path', ''):
        return False
    sid = payload.get('session_id')
    if not sid or not payload.get('transcript_path'):
        return False
    if console.transcript_provider(payload['transcript_path'], key) != key:
        return False                            # a late hook from the outgoing provider cannot claim the new seat
    if key == 'codex':
        from . import codex_remote
        expected = codex_remote.read_json(codex_remote.home_for(root) / 'colony-thread.json').get('thread')
        if expected and sid != expected:
            return False
    return True


def register(root, key, payload):
    if not scoped(root, key, payload):
        return False
    value = dict(provider=key, id=payload['session_id'], path=payload['transcript_path'])
    with locked(root):
        old = read(file(root, 'context-session.json'))
        # Only a SessionStart can replace an established session identity.
        if old and old['id'] != value['id'] and payload.get('hook_event_name') != 'SessionStart':
            return False
        atomic_json(file(root, 'context-session.json'), value)
    return True


def session(root):
    value = read(file(root, 'context-session.json'))
    wanted = providers.key(program(root))
    prior = console.saved_conversation(root, wanted)
    if value:
        family = console.transcript_provider(value['path'], value.get('provider'))
        if family == wanted or not prior:
            return dict(value, provider=family)
    # Existing project hooks already recorded this exact logical seat before R68.
    if prior:
        return dict(provider=prior['provider'], id=prior['conversation'], path=prior['transcript'])
    return None


def _text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(c.get('text', '') for c in content or [] if isinstance(c, dict) and c.get('type') in ('text', 'input_text', 'output_text'))


def transcript(s):
    """PROVIDER: incrementally read exact prose and last-request usage, not lifetime spend."""
    cache_file = board.cache() / 'context-cache' / (hashlib.sha256((s['provider'] + s['path']).encode()).hexdigest() + '.json')
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    with cache_file.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _transcript(s, cache_file)


def _transcript(s, cache_file):
    path = Path(s['path'])
    stat = path.stat()
    key = (str(path), s['provider'])
    cached = read(cache_file) or _cache.get(key)
    if cached and cached.get('version') != TRANSCRIPT_VERSION:
        cached = None  # Read again with the current command and turn evidence.
    if cached:
        cached['markers'] = set(cached['markers'])
        cached.pop('summary_carries', None)
        cached.setdefault('summary', '')
        cached.setdefault('carries', {}); cached.setdefault('preserved', []); cached.setdefault('call_at', None)
        cached['current'] = cached['exchanges'][-1] if cached['current'] and cached['exchanges'] else None
    if not cached or cached['inode'] != stat.st_ino or cached['offset'] > stat.st_size:
        cached = dict(version=TRANSCRIPT_VERSION, inode=stat.st_ino, offset=0, exchanges=[], current=None, tokens=None,
                      window=None, usage_at=0, call_at=None, markers=set(), summary='', compact=0, carries={}, preserved=[],
                      turn=None, turn_input=False, pending=False, turn_ended=0, line=0)
        _cache[key] = cached
    if cached['offset'] == stat.st_size:
        return cached
    with path.open() as stream:
        stream.seek(cached['offset'])
        while True:
            line = stream.readline()
            if not line or not line.endswith('\n'):
                break
            cached['offset'] = stream.tell()
            cached['line'] += 1
            try:
                event = json.loads(line)
            except ValueError:
                continue
            role, text = None, ''
            if s['provider'] == 'claude':
                if event.get('type') == 'attachment' and (event.get('attachment') or {}).get('type') == 'hook_success':
                    cached['markers'].update(re.findall(r'colony-restored-([a-f0-9]{16})', line))
                message = event.get('message') or {}
                if event.get('type') == 'assistant' and '<colony-carry id=' in line:
                    for cid in re.findall(r'<colony-carry id="([a-f0-9]{16})">', _text(message.get('content'))):
                        cached['carries'] = dict(list(cached['carries'].items())[-19:], **{event.get('uuid') or '': cid})
                if event.get('type') == 'system' and event.get('subtype') == 'compact_boundary':
                    # the messages it keeps word for word, by id: a carry-over among them is in context already
                    kept = ((event.get('compactMetadata') or {}).get('preservedMessages') or {})
                    kept = set(kept.get('allUuids') or kept.get('uuids') or [])
                    cached.update(tokens=None, usage_at=0, compact=cached['offset'], summary='',
                                  preserved=[cid for u, cid in cached['carries'].items() if u in kept])
                if event.get('isCompactSummary'):
                    cached['summary'] = _text(message.get('content'))
                if event.get('type') == 'assistant' and (usage := message.get('usage')):
                    cached['tokens'] = sum(usage.get(k, 0) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens', 'output_tokens'))
                    cached['usage_at'] = cached['offset']
                    cached['call_at'] = _when(event.get('timestamp')) or cached['call_at']
                if event.get('type') == 'assistant' and message.get('stop_reason') is not None:
                    cached['pending'] = message['stop_reason'] not in ('end_turn', 'stop_sequence')
                    if not cached['pending']:
                        cached['turn_ended'] = cached['offset']
                        cached['turn_ended_at'] = event.get('timestamp')
                if event.get('type') in ('user', 'assistant') and not event.get('isMeta') and not event.get('isCompactSummary'):
                    role, text = event['type'], _text(message.get('content'))
                    if role == 'user':
                        text = providers.get('claude').transcript_prompt(event, text)
                        if text is None:
                            cached['current'] = None
                            continue
                elif event.get('type') == 'attachment':
                    role, text = 'user', providers.get('claude').delivered_prompt(event)
                # PROVIDER: local command records can start with command-message, and can follow the raw invocation.
                command = text
                if event.get('type') == 'user' and event.get('isMeta') and '<command-name>' in line:
                    command = _text(message.get('content'))
                if event.get('type') == 'user' and command.lstrip().startswith('<command-') and re.fullmatch(
                        r'\s*(?:<(command-name|command-message|command-args)>.*?</\1>\s*)+', command, re.S):
                    name = re.search(r'<command-name>(/[^<\s]+)</command-name>', command)
                    args = re.search(r'<command-args>(.*?)</command-args>', command, re.S)
                    exchange = cached['current']
                    if name and exchange and len(exchange) == 1 and exchange[0]['text'].split() == (
                            name[1] + ' ' + (args[1] if args else '')).split():
                        cached['exchanges'].pop()
                        previous = cached.pop('command_previous', {})
                        if previous.get('displaced'):
                            cached['exchanges'].insert(0, previous['displaced'])
                        cached['input'] = previous.get('input')
                    cached['current'] = None
                    continue
            elif s['provider'] == 'codex':
                payload = event.get('payload') or {}
                if event.get('type') == 'response_item' and payload.get('type') == 'message':
                    role, text = payload.get('role'), _text(payload.get('content'))
                    if role == 'user':
                        cached['turn_input'] = True
                    if role == 'assistant':
                        role, text = None, ''  # Compaction's own model reply is also a response item.
                    if role == 'developer':
                        cached['markers'].update(re.findall(r'colony-restored-([a-f0-9]{16})', text))
                if event.get('type') == 'compacted':
                    # Only the summary itself: its replacement history keeps colony's own request verbatim.
                    cached.update(tokens=None, usage_at=0, compact=cached['offset'], summary=payload.get('message') or '')
                if event.get('type') == 'event_msg':
                    kind = payload.get('type')
                    if kind == 'task_started':
                        cached['current'] = None
                        cached.update(turn=payload.get('turn_id') or True, turn_input=False, pending=False)
                    if kind == 'task_complete' and (not cached['turn'] or cached['turn'] is True
                                                    or payload.get('turn_id') == cached['turn']):
                        cached.update(turn=None, pending=False, turn_ended=cached['offset'])
                    if kind == 'item_completed' and (payload.get('item') or {}).get('type') == 'AgentMessage':
                        role = 'assistant'
                        text = '\n'.join(c.get('text', '') for c in payload['item'].get('content', []) if c.get('type') in ('Text', 'text'))
                        phase = payload['item'].get('phase')
                        if phase in ('commentary', 'final_answer'):
                            cached['pending'] = phase == 'commentary'
                    if kind == 'token_count' and (info := payload.get('info')):
                        usage = info.get('last_token_usage') or {}
                        cached['tokens'] = usage.get('total_tokens')
                        cached['window'] = info.get('model_context_window')
                        cached['usage_at'] = cached['offset']
                        cached['call_at'] = _when(event.get('timestamp')) or cached['call_at']
            if not text or not text.strip():
                continue
            if role == 'user':
                if text.lstrip().startswith(('[colony]', '<local-command', '<command-name>', '<system-reminder>',
                                            '<environment_context>', '# AGENTS.md instructions', '<permissions instructions>')):
                    cached['current'] = None
                    continue
                exchange = [dict(role='user', text=text)]
                cached['person_at'] = _when(event.get('timestamp')) or cached.get('person_at')
                if s['provider'] == 'claude':
                    cached.pop('command_previous', None)
                    if text.lstrip().startswith('/'):
                        cached['command_previous'] = dict(input=cached.get('input'), displaced=(
                            cached['exchanges'][0] if len(cached['exchanges']) == TAIL_EXCHANGES else None))
                    cached['input'] = dict(input_line=cached['line'], input_at=event.get('timestamp'), input_kind='personal')
                cached['exchanges'].append(exchange)
                cached['exchanges'] = cached['exchanges'][-TAIL_EXCHANGES:]
                cached['current'] = exchange
            elif role == 'assistant' and cached['current'] is not None:
                cached['current'].append(dict(role='assistant', text=text))
    atomic_json(cache_file, dict(cached, markers=list(cached['markers'])))
    return cached


def _when(stamp):
    """A transcript's own time (ISO, "...Z") as seconds, or None."""
    try:
        return datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def retained(carry, summary):
    """The native summary holds the carry-over's own words; its id alone also appears in colony's request."""
    words = ' '.join((carry or '').split())
    return bool(words) and words in ' '.join((summary or '').split())


def tail(snapshot, budget=TAIL_BUDGET, skip_pending=False, source="the conversation's transcript"):
    if not skip_pending and (snapshot.get('turn') or snapshot.get('pending')):
        raise ValueError('The latest provider turn has not completed.')
    chosen, size, answered = [], 0, False
    for exchange in reversed(snapshot['exchanges']):
        # Only what the person said last can be waiting for its answer. A message they followed with another before
        # any reply has none of its own and never will: kept as said, no reason to wait (Nov 27: one such, two
        # exchanges back, held a project's move to another program for hours after its turn had ended).
        if not answered and not any(m['role'] == 'assistant' for m in exchange):
            if skip_pending:
                continue  # Native compaction retains its current input; keep earlier complete exchanges.
            raise ValueError('The latest personal exchange has not completed.')
        answered = True
        cost = sum(len(m['text'].encode()) + 64 for m in exchange)
        if size + cost > budget:
            if not chosen:
                chosen = [trim(exchange, budget, source)]   # alone over the budget: shortened, never a reason to wait
            break
        chosen.insert(0, exchange)
        size += cost
    return [m for exchange in chosen for m in exchange]


def _cut(text, size, end=False):
    """At most `size` UTF-8 bytes of the text, from its start or its end, never splitting a character."""
    data = text.encode()
    if size >= len(data):
        return text
    return (data[len(data) - size:] if end else data[:size]).decode(errors='ignore') if size > 0 else ''


def trim(exchange, budget, source):
    """The newest exchange when it alone is over the budget: its start (the request first) in up to half, its end
    (the latest reply) in the rest, and a plain mark where its middle is left out, counted like any message."""
    sizes = [len(m['text'].encode()) for m in exchange]
    note = lambda left: (f'[colony trimmed this exchange to fit the restoration budget: {left:,} bytes of its middle are '
                         f'left out here; the whole exchange is in {source}.]')
    room = budget - 64 - len(note(sum(sizes)).encode())     # the mark's own allowance, at its longest
    if room // 2 <= 64:
        raise ValueError('The latest whole exchange exceeds the restoration budget, too small even to trim.')
    start, spare, i = [], room // 2, 0
    while sizes[i] + 64 <= spare:                            # never all of it: then it would not be over the budget
        start.append(exchange[i])
        spare -= sizes[i] + 64
        i += 1
    if spare > 64:
        start.append(dict(exchange[i], text=_cut(exchange[i]['text'], spare - 64)))
    end, spare, j = [], room - sum(len(m['text'].encode()) + 64 for m in start), len(exchange)
    while j > i + 1 and sizes[j - 1] + 64 <= spare:
        end.insert(0, exchange[j - 1])
        spare -= sizes[j - 1] + 64
        j -= 1
    if spare > 64:                                           # the one that does not fit whole keeps its end
        end.insert(0, dict(exchange[j - 1], text=_cut(exchange[j - 1]['text'], spare - 64, end=True)))
    left = sum(sizes) - sum(len(m['text'].encode()) for m in start + end)
    return start + [dict(role='trimmed', text=note(left), left=left)] + end


def usage(root, payload):
    """PROVIDER: statusline telemetry is scoped to a registered Claude session."""
    s = session(root)
    if not s or s['provider'] != 'claude' or payload.get('session_id') != s['id']:
        return
    data = payload.get('context_window') or {}
    current = data.get('current_usage')
    if current and data.get('context_window_size'):
        atomic_json(file(root, 'context-usage.json'), dict(id=s['id'], at=time.time(),
                    tokens=sum(current.get(k, 0) or 0 for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens', 'output_tokens')),
                    window=data['context_window_size']))


def occupancy(root, s, snapshot):
    window = snapshot['window']
    if s['provider'] == 'claude':
        data = read(file(root, 'context-usage.json'))
        if data.get('id') == s['id']:
            window = data.get('window')
    return snapshot['tokens'], window


def log(root, job, status, reason='', after=None, **more):
    kept = job.get('tail', [])
    # a request trimmed at both ends is two pieces, either side of the mark: one exchange
    exchanges = sum(m['role'] == 'user' and not (n and kept[n - 1]['role'] == 'trimmed') for n, m in enumerate(kept))
    board.append(root, 'context-history.jsonl', dict(at=board.now(), id=job.get('id'), session=job.get('session'),
                 status=status, reason=reason, before=job.get('before'), exchanges=exchanges,
                 carry_bytes=len(job.get('carry', '').encode()), after=after, **more))


def carries(st):
    """Each conversation's last carry-over, by its id: one taken up again after another program's finds its own,
    and a new one starts with none."""
    kept = dict(st.get('carries') or {})
    if st.get('carry') and (st.get('job') or {}).get('session'):
        kept.setdefault(st['job']['session'], st['carry'])   # recorded before they were kept apart: its job's
    return kept


def with_discussion(text, span):
    return text + f'\n\nTheir discussion: colony history {span}' if span else text


def save_carry(root, st, sid, text, topics=None, discussion=None):
    text, written = board.keys_masked(text), board.now()
    entry = dict(text=text, at=written)
    if topics is not None:
        entry['topics'] = topics
    if discussion:
        entry['discussion'] = discussion
    kept = {key: c for key, c in carries(st).items() if key != sid}
    st['carries'] = dict(list(kept.items())[-3:] + [(sid, entry)])
    st.pop('carry', None)
    file(root, 'context-carried.md').write_text(with_discussion(text, discussion) + '\n')
    return written


def topic_parts(st, job, s, snap):
    current = dict(source=s['path'], boundary=snap['compact'])
    saved = (carries(st).get(s['id']) or {}).get('topics')
    if saved is not None:
        if saved['source'] == s['path'] and saved['boundary'] == snap['compact']:
            return dict(saved)
    elif job.get('session') == s['id'] and job.get('closed') and job.get('phase') in ('ready', 'requested'):
        # A closing queued by the previous version stored just the rendered closed section.
        current['closed'] = job.get('carry', '').removeprefix(CLOSED_HEADING + '\n')
    return current


def topic_carry(topics):
    parts = []
    if topics.get('open'):
        parts.append(OPEN_HEADING + '\n' + topics['open'])
    if topics.get('closed'):
        parts.append(CLOSED_HEADING + '\n' + topics['closed'])
    return '\n\n'.join(parts)


def clipboard_carry(root, limit=None):
    """The project's Clipboard as its agent gets it back (R379), read as it is handed over: kept with the topics, it
    would be as old as they are. Whatever is wrong with it, a restoration goes ahead."""
    from . import clipboard
    try:
        return clipboard.carry(root, clipboard.CARRY if limit is None else min(limit, clipboard.CARRY))
    except Exception:
        return 'The Clipboard (.board/clipboard.json) could not be read: colony clip show says why.' if limit is None or limit > 100 else ''


def restoration_budget(carry, root):
    """What is left for the recent exchanges, beside the carry-over and the Clipboard."""
    return max(0, min(TAIL_BUDGET, OUTPUT_BUDGET - RESTORATION_OVERHEAD - len(carry.encode())
                      - len(clipboard_carry(root).encode())))


def clipboard_open(root):
    from . import clipboard
    try:
        return clipboard.has(root)
    except Exception:
        return False


def restoration_slot(st, session_id):
    """A move and a native restoration can be outstanding in the same source conversation."""
    job = st.get('job') or {}
    if job.get('session') == session_id and job.get('phase') in ('prepared', 'emitted'):
        return 'job'
    if (st.get('native_compaction') or {}).get('session') == session_id:
        return 'native_compaction'
    return 'job'


def carry_reply(root, key, payload):
    if not register(root, key, payload):
        return False
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        slot = restoration_slot(st, payload['session_id'])
        restoration = st.get(slot) or {}
        if restoration.get('phase') == 'emitted' and restoration.get('session') == payload['session_id']:
            restored(root, st, slot)
        if job.get('phase') != 'requested' or job.get('session') != payload['session_id']:
            return False
        _, answer = program(root).turn_text(payload)
        match = re.search(r'<colony-carry id="' + re.escape(job['id']) + r'">([\s\S]*?)</colony-carry>', answer)
        if not match:
            return False
        carry = match[1].strip()
        size = len(carry.encode())
        open_only = job.get('closed')
        budget = OPEN_BUDGET if open_only else (MOVE_CARRY_BUDGET if job.get('move_to') else CARRY_BUDGET) + CARRY_SLACK
        if not carry or size > budget:
            reason = (f'Open topics need 1 to {budget:,} bytes (received {size:,}).' if open_only else
                      f'Carry-over was empty or too large ({size:,} bytes).')
            job.update(phase='deferred', reason=reason)
            st['retry_after'] = time.time() + COOLDOWN
            log(root, job, 'deferred', job['reason'])
        else:
            topics = (carries(st).get(job['session']) or {}).get('topics')
            s = session(root)
            discussion = None
            if open_only:
                topics = topic_parts(st, job, s, transcript(s))
                topics['open'] = carry
                carry = topic_carry(topics)
                discussion = topics.get('discussion')
                job['has_open'] = True
            if not job.get('move_to'):
                discussion = discussion or history.current_span(root, s['path'], program(root))
                if open_only and discussion:
                    topics['discussion'] = discussion
            carry_turn = payload.get('turn_id')
            if key == 'codex' and not carry_turn:
                carry_turn = transcript(s).get('turn')
            written = save_carry(root, st, job['session'], carry, topics=topics, discussion=discussion)
            job.update(phase='ready', carry=carry, written=written, carry_turn=carry_turn, discussion=discussion)
        atomic_json(file(root), st)
    return True


def before_compact(root, key, payload):
    if not register(root, key, payload):
        return
    s = session(root)
    snap = transcript(s)
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        # A destination may compact before its first prompt. It has no new carry to restore yet.
        if job.get('move_to') == key and job.get('phase') in ('moving', 'moved'):
            return
        if job.get('landing') and job.get('move_to') == key and job.get('session') == s['id']:
            if job['id'] in snap['markers']:
                restored(root, st)
            else:
                # Keep the same nonce for another delivery if the first never reached the transcript.
                job.update(phase='prepared', boundary=snap['offset'])
                atomic_json(file(root), st)
                return
        # Dec 10: native compaction in a long turn replaced the move already queued for its end.
        # Restore the source conversation separately while the move waits for its normal dispatch.
        slot = 'job'
        if (job.get('move_to') and job.get('session') == s['id']
                and job.get('phase') in ('due', 'requested', 'ready', 'moving', 'moved')):
            slot = 'native_compaction'
            job = st.get(slot) or {}
        else:
            st.pop('native_compaction', None)  # The new compaction supersedes any leftover restoration from a move.
        if job.get('session') != s['id'] or job.get('phase') not in ('ready', 'compacting', 'unknown', 'prepared'):
            st['carries'] = carries(st)                      # this conversation's own, before its job is replaced
            st.pop('carry', None)
            own = st['carries'].get(s['id']) or {}
            job = dict(id=secrets.token_hex(8), session=s['id'], carry=own.get('text', ''), written=own.get('at'),
                       discussion=own.get('discussion'), automatic=True)
        try:
            tail_snap = snap
            # PROVIDER: Codex opens an empty turn for manual compaction before PreCompact.
            # This hook is already inside native compaction; scheduled dispatch stays strict.
            # Clear only that turn in a copy, retaining pending/exchange completion checks.
            if (key == 'codex' and snap.get('turn') and snap.get('current') is None
                    and not snap.get('turn_input', True)):
                tail_snap = dict(snap, turn=None)
            recent = tail(tail_snap, restoration_budget(job.get('carry') or '', root),
                          skip_pending=job.get('automatic', False), source=s['path'])
        except ValueError as err:
            # Never interrupt a native emergency compaction. Keep the source recoverable.
            recent = []
            job['tail_deferred'] = str(err)
        if job.get('phase') != 'prepared':
            job['prepared_at'] = time.time()
        # A scheduled refresh can coincide with compaction inside a new turn. An empty
        # compaction turn has no ongoing request, even though it also has a turn id.
        job['mid_turn'] = bool(snap.get('turn') and snap.get('turn_input'))
        job.update(phase='prepared', tail=recent, before=snap['tokens'], source=s['path'], boundary=snap['offset'])
        st[slot] = job
        atomic_json(file(root), st)


def historical(root, job, *, omit_carry=False):
    marker = 'colony-restored-' + job['id']
    if job.get('from_provider'):                  # R189: carried over to another program, no native summary there
        opening = (f"[{marker}] This project's agent moved from {providers.get(job['from_provider']).label} to "
                   f"{providers.get(job['move_to']).label} at a break (R189); what follows is its conversation there, "
                   'carried over: historical context, not a new request. ')
        omit_carry = False
    else:
        opening = (f'[{marker}] Historical context restored after compaction, not a new request. ')
    carry = ('The native summary already retains this carry-over (in its summary, or the messages it kept word for word); '
             'its text is not repeated here.' if omit_carry else
             f"Carry-over recorded {job.get('written') or 'before this refresh'}:\n{job.get('carry') or '(none)'}")
    head = (opening + 'Do not redo actions from these exchanges. Current user instructions take precedence. '
            + ('' if job.get('from_provider') else
               'The carry-over may predate the native summary; use that summary for newer progress. ')
            + 'Read the current Vision, roadmap, notes and gates for durable project state. Recent sections: colony history. '
            'Search all sections: colony history --search WORDS. An item\'s dates and history: colony history --item R#.\n'
            + with_discussion(carry, job.get('discussion')) + '\n\n')
    text = '\n\n'.join(m['text'] if m['role'] == 'trimmed' else m['role'] + ' (verbatim historical text):\n' + m['text']
                        for m in job.get('tail', []))
    if job.get('tail_deferred'):
        text += '\n\nThe complete recent exchange is retained in ' + job['source'] + '; ' + job['tail_deferred']
    # what is open goes on from the agent's own topics; it gives way where the list grew since the exchanges were chosen
    clip = clipboard_carry(root, OUTPUT_BUDGET - len((head + text).encode()) - 2)
    return head + (clip + '\n\n' if clip else '') + text


def restored(root, st, slot='job'):
    job = st[slot]
    if landing := job.pop('landing', None):
        from . import usage
        usage.remember(root, job['from_provider'], job['move_to'], landing['kind'])
        log(root, job, 'moved', landing['reason'],
            **({'unasked': job['unasked']} if job.get('unasked') else {}))
    job['phase'] = 'restored'
    st['last'] = time.time()
    snap = transcript(session(root))
    st['await_usage'] = max(snap['compact'], job.get('boundary', 0))
    st['retry_after'] = time.time() + COOLDOWN
    # Why it holds what it holds, so a restoration without a carry-over or exchanges can be explained later.
    trimmed, why = sum(m.get('left', 0) for m in job.get('tail', [])), []
    if not job.get('carry'):
        why.append('Native compaction, and no carry-over is recorded in this conversation yet.')
    if job.get('tail_deferred'):
        why.append(job['tail_deferred'])
    if trimmed:
        why.append(f'The newest exchange was restored trimmed: {trimmed:,} bytes of its middle left out.')
    log(root, job, 'restored', ' '.join(why), trigger='native' if job.get('automatic') else 'scheduled',
        cause=job.get('reason'), carry_at=job.get('written'), trimmed=trimmed)
    if slot == 'native_compaction':
        st.pop(slot)
    atomic_json(file(root), st)


def sizes(window):
    """The floor and the two reminder sizes; a small window scales them down so each comes before the soft refresh."""
    w = window or 200_000
    return min(FLOOR, int(w * .3)), tuple(min(size, int(w * share)) for size, share in zip(REMIND, (.4, .5)))


def started(job, now):
    """When a refresh was sent into the conversation, or its program said it began one of its own; for a job that
    records neither, when its carry was written (for the program's own that is an earlier refresh's: it read
    "87 minutes ago", Dec 22)."""
    if at := job.get('asked') or job.get('prepared_at'):
        return at
    try:
        return board.epoch(job['written'])
    except (KeyError, TypeError, ValueError):
        return now


def close_topic(root, note=None, parked=False, *, open_text=None):
    """Record the open topics, a closing line, or both. A closing above the floor queues a refresh."""
    if (note is not None and not note.strip()) or (note is None and open_text is None):
        raise ValueError('Write what the topic settled, or which item it was parked in and its open question.')
    if open_text is not None:
        open_text = open_text.strip()
        if not open_text:
            raise ValueError('Write where each open topic stands and its open question, or use --open "nothing open".')
        size = len(open_text.encode())
        if size > OPEN_BUDGET:
            raise ValueError(f'Shorten the open topics to {OPEN_BUDGET:,} bytes or fewer (they are {size:,}).')
    s = session(root)
    if not s or s['provider'] != providers.key(program(root)):
        raise ValueError("This project's conversation isn't registered with colony yet.")
    snap = transcript(s)
    tokens, window = occupancy(root, s, snap)
    floor, _ = sizes(window)
    small = ''
    if note is not None and (tokens is None or tokens < floor):
        small = (f'The topic stays in context ({(tokens or 0) // 1000}k tokens, under {floor // 1000}k). '
                 'Colony saves closing lines when the conversation is large enough to refresh.')
        note = None
        if open_text is None:
            return small
    with locked(root):
        st = read(file(root)) or dict(last=time.time())
        job = st.get('job') or {}
        if job.get('move_to') and job.get('phase') in LIVE + ('moving',):
            label = providers.get(job['move_to']).label
            raise ValueError(f'The handoff to {label} will carry this conversation at the next break. '
                             'Update its topics after the handoff.')
        mine = job.get('session') == s['id']
        # PROVIDER: Claude Code prepares its own compaction ahead: its hook comes as it starts, the turn goes on, and
        # it lands minutes later (up to 32 seen, Dec 22). Topics recorded in between go with it.
        ahead = mine and job.get('automatic') and job.get('phase') == 'prepared'
        if mine and not ahead and job.get('phase') in ('compacting', 'prepared', 'emitted', 'unknown'):
            ago = int((time.time() - started(job, time.time())) // 60)
            raise ValueError(f'A refresh of this conversation is under way (started {ago} minutes ago); it finishes at '
                             'your next pause, or gives up 15 minutes after it started. Update its topics then.')
        topics = topic_parts(st, job, s, snap)
        if open_text is not None:
            topics['open'] = open_text
        if note is not None:
            note = note.strip()
            earlier = topics.get('closed', '')
            base = (earlier + '\n' if earlier else '') + ('- Parked: ' if parked else '- Settled: ')
            room = CLOSED_BUDGET - len(base.encode())
            size = len(note.encode())
            if size > room:
                raise ValueError(f'Shorten the closing line to {max(0, room):,} bytes or fewer (it is {size:,}). '
                                 f'The closing lines share {CLOSED_BUDGET:,} bytes.')
            topics['closed'] = base + note
        carry = topic_carry(topics)
        has_open = bool(topics.get('open') or clipboard_open(root))      # its Clipboard says what is open (R379)
        discussion = topics.get('discussion') or history.current_span(root, s['path'], program(root))
        if discussion:
            topics['discussion'] = discussion
        written = save_carry(root, st, s['id'], carry, topics=topics, discussion=discussion)
        pending = mine and job.get('closed') and job.get('phase') in ('ready', 'requested')
        if ahead:
            job.update(carry=carry, written=written, discussion=discussion)
            try:                                             # a longer carry-over leaves less room for the exchanges
                job['tail'] = tail(snap, restoration_budget(carry, root), skip_pending=True, source=s['path'])
                job.pop('tail_deferred', None)
            except ValueError as err:
                job.update(tail=[], tail_deferred=str(err))
            if note is not None:
                log(root, job, 'topic closed', 'parked' if parked else 'settled')
        elif pending or note is not None:
            if not pending:
                job = st['job'] = dict(id=secrets.token_hex(8), session=s['id'], closed=True, before=tokens,
                                       reason='topic closed')
            job.update(phase='ready', carry=carry, written=written, has_open=has_open, discussion=discussion)
            if note is not None:
                log(root, job, 'topic closed', 'parked' if parked else 'settled')
        atomic_json(file(root), st)
    if note is None:
        return ('Open topics recorded. ' + small).rstrip()
    said = ('Closed. Your program is already compacting this conversation; the closing goes with it.' if ahead else
            f'Closed. Colony refreshes your context at your next pause ({tokens // 1000}k tokens now).')
    if not has_open:
        said += (' Before ending this reply, run colony topic-closed --open "where each open topic stands and its open '
                 'question", or colony topic-closed --open "nothing open".')
    return said


def reminder(root, st):
    """R144: one line on closing topics as the conversation first passes each reminder size since it was last
    compacted. Called under the lock."""
    s = session(root)
    if not s:
        return ''
    snap = transcript(s)
    tokens, window = occupancy(root, s, snap)
    if tokens is None:
        return ''
    marks = [m for m in sizes(window)[1] if tokens >= m]
    seen = st.get('reminded') or {}
    if seen.get('session') != s['id'] or seen.get('compact') != snap['compact']:
        seen = dict(session=s['id'], compact=snap['compact'], at=[])
    if not set(marks) - set(seen['at']):
        return ''
    st['reminded'] = dict(seen, at=sorted(set(seen['at']) | set(marks)))
    atomic_json(file(root), st)
    return (f"[colony] This conversation is at {tokens // 1000}k tokens. Has a topic ended? If so, close it within "
            f'this reply and record what stays open, as `{board.GUIDES / "topics.md"}` says.')


def on_prompt(root, key, payload):
    if not register(root, key, payload):
        return ''
    event = payload.get('hook_event_name')
    compact_start = payload.get('source') == 'compact'
    if not compact_start and event != 'UserPromptSubmit':
        return ''
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        if (job.get('phase') == 'moved' and event == 'UserPromptSubmit' and key == job.get('move_to')
                and payload['session_id'] != job.get('from_session')):
            # R189: the moved agent's new conversation takes its carry-over at its first prompt, once
            text = historical(root, job)
            if len(text.encode()) > OUTPUT_BUDGET:
                raise ValueError('Restoration exceeds the provider output budget; retained for recovery.')
            job.update(session=payload['session_id'], phase='prepared')
            st['job'], st['session'] = job, payload['session_id']
            # Future native compactions must start from the incoming decisions, even on a return.
            save_carry(root, st, job['session'], job['carry'])
            atomic_json(file(root), st)
            return text
        slot = restoration_slot(st, payload['session_id'])
        job = st.get(slot) or {}
        if (compact_start and job.get('session') == payload['session_id'] and job.get('phase') == 'deferred'
                and job.pop('unreported', None)):
            # given up on, and landed after all: prepared ahead, it can take longer than TIMEOUT (five on Dec 22 came
            # back with nothing restored)
            job['phase'] = 'prepared'
            job.pop('reason', None)
            atomic_json(file(root), st)
        if job.get('session') != payload['session_id'] or job.get('phase') not in ('prepared', 'emitted'):
            return '' if compact_start else reminder(root, st)
        snap = transcript(session(root))
        if job['id'] in snap['markers']:
            restored(root, st, slot)
            return ''
        if not compact_start and not job.get('landing') and snap['compact'] <= job.get('boundary', snap['offset']):
            return ''  # PreCompact is not evidence that compaction succeeded.
        text = historical(root, job, omit_carry=retained(job.get('carry'), snap.get('summary'))
                          or job['id'] in snap.get('preserved', []))
        if len(text.encode()) > OUTPUT_BUDGET:
            raise ValueError('Restoration exceeds the provider output budget; retained for recovery.')
        return text


def delivered(root, payload):
    """Called only after the hook has flushed its context to the provider."""
    with locked(root):
        st = read(file(root))
        slot = restoration_slot(st, payload.get('session_id'))
        job = st.get(slot) or {}
        if job.get('phase') == 'prepared' and job.get('session') == payload.get('session_id'):
            job['phase'] = 'emitted'
            atomic_json(file(root), st)


def safe(root, why=None, details=None):
    """Whether a refresh may be sent into the console now. `why`, a list, is given the reason it may not (R230: a
    refresh that waited unlogged for a free console left nothing to say why)."""
    reason = unsafe(root) if details is None else unsafe(root, details)
    if reason and why is not None:
        why.append(reason)
    return not reason


def unsafe(root, details=None):
    """Why a refresh may not be sent into the console now, or ''."""
    from . import mail, throttle, usage as limits
    if why := throttle.reason(root):
        if details is not None:
            details['reason'] = 'throttled'
        return why
    name = seat(root)
    if not console.running(name):
        if details is not None:
            details.update(reason='console_off', state='off', attached=False, draft=False, resting=False)
        return 'Its console is not running.'
    attached = console.attached(name)
    draft = console.drafting(name) if not attached or details is not None else False
    screen = None
    if details is not None:
        screen = console.snapshot(root, name=name, lines=1)
        details.update(state=screen['state'], attached=attached, draft=draft, resting=bool(screen.get('resting')))
    if attached:
        if details is not None:
            details['reason'] = 'console_attached'
        return 'Its console is open on a screen.'
    if draft:
        if details is not None:
            details['reason'] = 'console_draft'
        return 'Text is being written in its box.'
    held = limits.paused()
    leaving = (read(file(root)).get('job') or {}).get('move_to')
    # a pause holds a refresh, but not the move out of the program it holds the project on (R189): that move is
    # how its work goes on elsewhere, and the carry-over is one short turn on what that program has left
    # a turn over while its helpers still work is no turn to wait for: a lead that waits hours on them would otherwise
    # pass its cache's hour, and the report that wakes it write the whole conversation back (R193, Nov 28)
    if screen is None:
        screen = console.snapshot(root, name=name, lines=1)
    if screen['state'] != 'idle' and not screen.get('resting'):
        if details is not None:
            details['reason'] = 'console_state'
        return f"Its console's screen reads {screen['state']}, not idle."
    if str(root) in held and not (leaving and leaving != held[str(root)].get('provider')):
        if details is not None:
            pause = held[str(root)]
            details.update(reason='usage_pause', threshold=limits.week_limits(root).get(pause.get('provider')),
                           reset_at=_context_time(pause.get('resets_at')))
        return 'A usage pause holds it.'
    if str(root) in held and (mail.blocker(root) or {}).get('code') == 'usage-pause':
        # only a move gets here (above): it doesn't wait for what the same hold keeps from delivery, or it waits till
        # the week resets (Nov 30); the carry-over request takes nothing with it (holds_delivery), and what was kept
        # reaches the new session at its first prompt. Urgent mail the hold lets through is still waited for.
        urgent = next((m for m in mail.read_inbox(root) if not m['delivered_at'] and m.get('urgent')), None)
        if urgent and details is not None:
            details.update(reason='mail_waiting', input_id=urgent.get('id'), mail_wake=True)
        return 'Urgent mail waits to be delivered first.' if urgent else ''
    # quiet mail, like a quiet note, waits for the next turn or the idle mark (quiet_mark), never for the refresh:
    # waited for, it held the refresh, the refresh held the turn, and the project sat (Dec 2)
    note = next((n for n in board.open_notes(root) if not n['delivered_at'] and not n.get('quiet')), None)
    if note:
        if details is not None:
            details.update(reason='note_waiting', input_id=note.get('id'))
        return 'A note waits to be delivered first.'
    # Dec 10: the watcher kept plain HOLD mail for the next turn, and the refresh held that same turn.
    pending = [m for m in mail.read_inbox(root) if not m['delivered_at'] and not m.get('quiet')]
    if pending:
        verdicts = mail.verdicts(root)
        blocking = next((m for m in pending if verdicts.get(m['id'], {}).get('wake', True)), None)
        if blocking:
            if details is not None:
                details.update(reason='mail_waiting', input_id=blocking['id'], mail_wake=True, quiet=False)
            return 'Mail waits to be delivered first.'
    return ''


def holds_delivery(root, prompt):
    """Whether a prompt is colony's carry-over request, a refresh's or a move's (R189): it is answered with nothing
    else, so the notes and mail not yet handed over wait for the next ordinary prompt (after a move, the new session's
    first, where the move's carry-over is taken up too). Handed with a refresh's request, they were summed up as not
    yet acted on and no turn followed: a project sat five hours, Dec 7, with the quiet message that freed its work."""
    job = read(file(root)).get('job') or {}
    return bool(job.get('id') and f"[colony] Context carry-over ({job['id']})" in (prompt or ''))


def refreshing(root):
    """Only a live refresh of the current conversation holds continuation. A
    closed topic still waiting for its pause holds nothing until it is dispatched, unless the conversation has also
    passed the refresh size: then it stands in for the size's refresh, which would hold (R230, Dec 4: a topic closed
    at a turn's end, and Codex's goal began the next turn a second later, before colony looked)."""
    s, job = session(root), read(file(root)).get('job') or {}
    if job.get('move_to') and job.get('phase') in ('moving', 'moved'):
        return time.time() - (job.get('told_at') or job.get('moved_at') or job.get('asked') or time.time()) < TIMEOUT
    if not (s and s['provider'] == providers.key(program(root))
            and job.get('session') == s['id'] and job.get('phase') in LIVE):
        return False
    if job.get('automatic_kind') in ('pace', 'return') and job.get('phase') == 'due' and job.get('waiting') and not job.get('refresh_due'):
        return False
    if (s['provider'] == 'codex' and job['phase'] in ('prepared', 'emitted') and not job.get('move_to')
            and job.get('source') == s['path'] and 'boundary' in job):
        # PROVIDER: Codex queues the compact SessionStart hook for its next request. Once the native compaction
        # turn ends, let the goal start that request and leave the carry-over ready for the hook.
        try:
            snap = transcript(s)
        except (OSError, ValueError, KeyError):
            return True
        return not (snap['turn_ended'] > snap['compact'] > job['boundary'])
    if job.get('closed') and job['phase'] == 'ready' and not job.get('asked'):
        try:
            tokens, window = occupancy(root, s, transcript(s))
        except (OSError, ValueError, KeyError):
            return False
        return bool(window and tokens is not None and tokens >= window * SOFT)
    return True


def due(root, st, tokens, window, now, quiet=None, details=None):
    """The one test that both holds continuation for a new refresh and starts it. `quiet`: seconds since the
    conversation's last model call."""
    for held, reason in ((now < st.get('retry_after', 0), 'cooldown'),
                         (st.get('await_usage') is not None, 'awaiting_usage'),
                         (st.get('ineffective'), 'ineffective_restoration'), (tokens is None, 'missing_usage')):
        if held:
            if details is not None:
                details['reason'] = reason
            return None
    if window and tokens >= window * SOFT:
        if details is not None:
            details['reason'] = 'context_threshold'
        return 'context threshold'
    life = program(root).cache_life
    if life and quiet is not None and tokens >= QUIET_FLOOR and life * QUIET[0] <= quiet < life * QUIET[1]:
        from . import mail
        waiting_mail, waiting_notes = quiet_waiting(root)
        if (waiting_mail or waiting_notes) and not mail.blocker(root):
            if details is not None:
                details.update(reason='idle_mark_delivery', input_id=(waiting_mail or waiting_notes)[0].get('id'), quiet=True)
            return None             # the idle mark gives them a turn first; the refresh comes at the next quiet stretch
        return 'quiet before its cache runs out'
    return None


def refresh_soon(root, st, tokens, window, now, called):
    """The next predictable refresh is the quiet-cache window, if it is still ahead."""
    life = program(root).cache_life
    if not life or called is None:
        return False
    start = called + life * QUIET[0]
    return now < start <= now + MOVE_REFRESH_WITHIN and bool(due(root, st, tokens, window, start, life * QUIET[0]))


def _quiet_for(root, now=None):
    """(seconds since the conversation's last call, its cache's life), or None where that can't be read."""
    s = session(root)
    if not s or s['provider'] != providers.key(program(root)):
        return None
    try:
        at = transcript(s).get('call_at')
    except (OSError, ValueError, KeyError):
        return None
    return ((now or time.time()) - at, program(root).cache_life or 3600) if at else None


def quiet_mark(root, now=None):
    """Whether the conversation sits at its idle mark: quiet for the same stretch of its cache's life as the quiet
    refresh (50 to 57 minutes of an hour; of an hour where the program names no cache life). Quiet mail and notes
    waiting then get an ordinary turn (monitor.py), while it costs a cache read: the person's idea, Dec 7, after First
    Shift sat five hours with the quiet message that freed its work."""
    quiet = _quiet_for(root, now)
    return bool(quiet) and quiet[1] * QUIET[0] <= quiet[0] < quiet[1] * QUIET[1]


def quiet_cold(root, now=None):
    """Whether quiet mail reaching this project now finds it past its idle mark: asleep, or quiet longer than the
    mark's stretch. A small model then reads it, as it reads plain mail between turns (monitor.py): what needs the
    agent gets a turn now, what needs nothing waits for the next one (the person, Dec 7: no project idle with mail).
    Colony's quiet notes wait for the next turn or the mark."""
    from . import hibernate
    if hibernate.asleep(root):
        return True
    quiet = _quiet_for(root, now)
    return bool(quiet) and quiet[0] >= quiet[1] * QUIET[1]


def quiet_waiting(root):
    """(mail, notes): the quiet ones not yet handed over that the idle mark hands to an agent at its prompt (and its
    mail a small model reads past it). Not what the person left for the next turn (R214: they chose it wake no one), nor a
    vision update."""
    from . import mail, vision
    return ([m for m in mail.read_inbox(root) if not m['delivered_at'] and m.get('quiet') and not m.get('low')],
            [n for n in board.open_notes(root) if not n['delivered_at'] and n.get('quiet') and not n.get('low')
             and not vision.is_update(n)])


def carry_finishing(job, snapshot):
    """Stop can deliver the carry just before its native turn-complete event reaches the transcript."""
    return bool(job.get('carry_turn') and snapshot.get('turn') == job['carry_turn'])


MOVED = '[colony] This project now runs on {label}. Your conversation so far comes with this message: carry on where it stopped.'


def first_word(root):
    """A moved agent's first word, typed once its new console takes input: typed at once, as the console came up, it
    was lost, and the agent sat at an empty box with its carry-over untaken (Nov 24). Each tick tries until it lands."""
    from . import throttle
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        if job.get('phase') != 'moved' or job.get('told'):
            return False
    if throttle.reason(root):
        return False
    if not console.type_into(seat(root), MOVED.format(label=providers.get(job['move_to']).label)):
        return False
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('id') == job['id']:
            current['told'] = True
            current['told_at'] = time.time()
            atomic_json(file(root), st)
    return True


def tick(root):
    check = dict(last_checked_at=time.time(), stage='session', session=None, program=None,
                 last_call_at=None, tokens=None, context_window=None)
    try:
        _tick(root, check)
    except (OSError, ValueError, KeyError) as err:
        check.update(reason='read_error', error=type(err).__name__)
        raise
    finally:
        _quiet_window(root, check)


def _context_time(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds)) if seconds is not None else None


def _quiet_log(root, check):
    fields = {key: value for key, value in check.items() if key not in ('start', 'end', 'done', 'stage')}
    for key in ('last_call_at', 'last_checked_at'):
        fields[key] = _context_time(fields.get(key))
    board.append(root, 'context-history.jsonl', dict(at=board.now(), status='quiet_refresh_window',
                 project=Path(root).name, **fields))


def _quiet_job(check, job):
    reason = job.get('reason')
    if job.get('move_to'):
        cause = 'provider_move'
    elif job.get('closed'):
        cause = 'topic_closed'
    elif reason == 'quiet before its cache runs out':
        cause = 'quiet_refresh'
    elif reason == 'context threshold':
        cause = 'context_threshold'
    else:
        cause = 'native_compaction'
    check.update(job_id=job.get('id'), phase=job['phase'], job_cause=cause,
                 move_to=job.get('move_to'), last_wait=job.get('waiting'))


def _quiet_window(root, check):
    """Keep the last evaluation for each open window, and write its decision once."""
    previous = _quiet_windows.get(root)
    now = check['last_checked_at']
    anchor = check.get('last_call_at')
    same = previous and all(previous.get(key) == check.get(key) for key in ('session', 'program', 'last_call_at'))
    error = None
    if check.get('reason') == 'read_error':
        error = (check['session'], check['program'], check['stage'], check['error'])
    repeated_error = error is not None and _quiet_errors.get(root) == error
    if error:
        _quiet_errors[root] = error
    else:
        _quiet_errors.pop(root, None)
    pending = previous and not previous.get('done')
    if pending:
        if anchor is None and previous['start'] <= now < previous['end']:
            previous.update(last_checked_at=now, reason=check.get('reason', 'missing_usage'))
            if error:
                previous.update(error=check['error'], error_stage=check['stage'])
            return
        if now >= previous['end'] or (anchor is not None and not same):
            closed_at = anchor if previous['session'] == check['session'] and anchor is not None else now
            if now >= previous['end'] or closed_at >= previous['start']:
                _quiet_log(root, dict(previous, outcome='skipped', reason=previous.get('reason', 'window_not_observed')))
            previous['done'] = True
    if error and not repeated_error and not (check.get('start', now + 1) <= now < check['end']):
        _quiet_log(root, dict(check, outcome='error', error_stage=check['stage']))
    if check.get('end', 0) <= now or (same and previous.get('done')):
        return
    if check.get('outcome') == 'dispatched':
        _quiet_log(root, check)
        check['done'] = True
    _quiet_windows[root] = check


def _tick(root, check):
    from . import lead_moves, throttle, usage
    pending = read(file(root)).get('job') or {}
    if pending.get('phase') == 'moving':
        if pending.get('launch') and providers.key(program(root)) == pending['move_to']:
            return _launch_move(root, pending)
        # Interrupted before the settings changed: repeat the safety and model checks first.
        return _retry_move(root, pending, 'Rechecking the move after an interrupted launch.')
    first_word(root)
    s = session(root)
    selected = program(root)
    check.update(program=providers.key(selected), session=s['id'] if s else None)
    if not s or s['provider'] != check['program']:
        check['reason'] = 'provider_mismatch' if s else 'no_session'
        return
    check['stage'] = 'transcript'
    snap = transcript(s)
    tokens, window = occupancy(root, s, snap)
    now = time.time()
    called = snap.get('call_at')
    quiet = now - called if called is not None else None
    check.update(last_checked_at=now, last_call_at=called, tokens=tokens, context_window=window, stage='refresh')
    if selected.cache_life and called is not None and (tokens is None or tokens >= QUIET_FLOOR):
        check.update(start=called + selected.cache_life * QUIET[0], end=called + selected.cache_life * QUIET[1])
    in_window = check.get('start', now + 1) <= now < check['end']

    def blocked(reason, wait=None, **details):
        if in_window:
            check.update(details)
            if check.get('reason') != 'existing_job':
                check['reason'] = reason
            if wait:
                check['last_wait'] = wait

    def blocked_on_turn(why, snapshot):
        if in_window and why.startswith('The latest personal exchange'):
            blocked('unanswered_exchange', why, last_turn_end_at=snapshot.get('turn_ended_at'), **(snapshot.get('input') or {}))
        else:
            blocked('provider_turn', why)

    budget = min(TAIL_BUDGET, int((window or 200_000) * .08))
    try:
        tail(snap, budget, source=s['path'])
        unfinished = ''
    except ValueError as err:
        unfinished = str(err)
    throttled = throttle.reason(root, now)
    # The watcher's first look at a conversation is its baseline. Past work in an idle console is no new break.
    turn = (s['id'], snap['inode'], snap['turn_ended'])
    prior = _breaks.get(root, turn)
    _breaks[root] = turn
    fresh_break = prior[:2] == turn[:2] and prior[2] < turn[2]
    with locked(root):
        st = read(file(root)) or dict(last=now)
        job = st.get('job') or {}
        was = st.get('session') or job.get('session')
        if was and was != s['id']:
            # A deliberately new conversation, or another program's, has its own cursor and transient state. Each
            # keeps its own carry-over, so one taken up again (a program switch and back) restores it as before.
            log(root, dict(session=s['id']), 'new conversation', f'The console moved here from conversation {was}; '
                'its refresh state starts afresh, and each conversation keeps its own carry-over.')
            keep = job if job.get('move_to') and job.get('phase') in ('moved', 'prepared', 'emitted') else {}
            st, job = dict(last=now, carries=carries(st), **({'job': keep} if keep else {})), keep
        st['session'] = s['id']
        native = st.get('native_compaction') or {}
        if native.get('session') == s['id'] and native.get('phase') == 'emitted' and native['id'] in snap['markers']:
            restored(root, st, 'native_compaction')
        phase = job.get('phase')
        dispatch = job.get('asked', job.get('prepared_at'))
        prepared_timed_out = (phase == 'prepared' and job.get('session') == s['id'] and not job.get('move_to')
                              and job.get('source', s['path']) == s['path'] and dispatch is not None and now - dispatch >= TIMEOUT)
        completion = transcript(s) if prepared_timed_out else snap
        if (phase in ('prepared', 'emitted') and job.get('session') == s['id']
                and job['id'] in completion['markers']):
            restored(root, st)
            phase = 'restored'
            prepared_timed_out = False
        if st.get('await_usage') is not None and snap['usage_at'] > st['await_usage']:
            log(root, job, 'usage after restoration', after=tokens)
            st.pop('await_usage', None)
            if window and tokens is not None and tokens >= window * SOFT:
                st['ineffective'] = 'Restored context remains above the soft threshold; further scheduled refresh waits for reduction.'
                log(root, job, 'deferred', st['ineffective'], after=tokens)
        if window and tokens is not None and tokens < window * SOFT:
            st.pop('ineffective', None)
        reason = due(root, st, tokens, window, now, quiet, check if in_window else None)
        if in_window and phase in LIVE + ('moving',):
            _quiet_job(check, job)
            if check['job_cause'] != 'quiet_refresh' or job.get('at', 0) < check['start']:
                check['reason'] = 'existing_job'
        mute = None if throttled else silent(root, job, s, now)
        # a move waits for the turn instead (Nov 27: put off, it was never taken up again, and the next refresh replaced it),
        # and so does a refresh still due (R230), for a while
        through = phase == 'due' and reason and now - job.get('at', now) < TURN_WAIT
        closed = phase == 'ready' and job.get('closed')
        closed_expired = False
        if unfinished and closed and (job.get('asked') or (window and tokens is not None and tokens >= window * SOFT)):
            # A closing holds continuation at the refresh size or after its request is sent. Limit the wait when a
            # turn end never arrives, as for a refresh due while a turn runs.
            closed_expired = now - job.setdefault('at', job.get('asked') or now) >= TURN_WAIT
        if unfinished and phase in ('due', 'ready') and not job.get('move_to') and not through and (
                closed_expired or not (closed or (phase == 'ready' and carry_finishing(job, snap)))):
            if (phase == 'due' and reason) or closed_expired:
                unfinished = f'{unfinished} It stayed so for {TURN_WAIT // 60} minutes; the refresh waits a while.'
                st['retry_after'] = now + COOLDOWN
            job.update(phase='deferred', reason=unfinished)
            log(root, job, 'deferred', unfinished)
        elif phase == 'requested' and now - job['asked'] > TIMEOUT and not (mute or throttled):
            job.update(phase='deferred', reason='No fresh carry-over arrived; conversation left intact.')
            st['retry_after'] = now + COOLDOWN
            log(root, job, 'deferred', job['reason'])
        elif phase == 'compacting' and now - started(job, now) > TIMEOUT:
            # typed in, but its hooks never reached colony (or it never ran): don't hold the next refresh for ever
            job.update(phase='deferred', reason='The compaction never reported back; its carry-over is kept.')
            st['retry_after'] = now + COOLDOWN
            log(root, job, 'deferred', job['reason'])
        elif prepared_timed_out and completion['compact'] <= job.get('boundary', completion['offset']):
            # Re-read under the state lock before releasing the slot a completion hook may still need.
            kept = carries(st)
            if job.get('carry'):
                kept.setdefault(s['id'], dict(text=job['carry'], at=job.get('written')))
            st['carries'] = kept
            job.update(phase='deferred', reason='The compaction never reported back; its carry-over is kept.',
                       unreported=True)
            st['retry_after'] = now + COOLDOWN
            log(root, job, 'deferred', job['reason'], reason_code='compaction_completion_missing', phase='prepared',
                prepared_at=_context_time(job.get('prepared_at')), dispatch_at=_context_time(job.get('asked')),
                boundary_at_dispatch=job.get('boundary'), last_boundary=completion['compact'])
            blocked('compaction_completion_missing', job['reason'], phase='prepared')
        elif phase == 'moved' and now - (job.get('told_at') or job.get('moved_at', now)) > TIMEOUT and not throttled:
            if not job.get('late'):
                job['late'] = True
                log(root, job, 'waiting', 'The destination has not taken its carry. Keep it for the next prompt.')
        elif phase == 'due' and not reason and not job.get('move_to'):
            st.pop('job')
            job = {}
        elif phase not in LIVE and reason:
            # Recorded before anything is sent, a turn still running or not, so continuation stays held while the
            # input becomes idle: held only once the turn had ended, Codex's goal had begun the next one (R230)
            job = st['job'] = dict(id=secrets.token_hex(8), session=s['id'], phase='due', before=tokens, reason=reason,
                                   at=now)
            if in_window:
                _quiet_job(check, job)
        elif phase == 'due' and reason:
            job['before'] = tokens                   # what it refreshes, when it does
        atomic_json(file(root), st)
    due_refresh = job.get('phase') == 'due' and not job.get('move_to')
    choice = lead_moves.selected(root, now)
    back = {} if choice else lead_moves.homeward(root, now)
    choice = choice or back
    if choice and (due_refresh or (fresh_break and not unfinished and job.get('phase') not in LIVE + ('moving',)
                                   and not refresh_soon(root, st, tokens, window, now, called))):
        to, why = (back['to'], back['reason']) if back else usage.pace_move(root, now)
        if to == choice['to']:
            try:
                job = move(root, to, automatic=why, automatic_kind='return' if back else 'pace')
                mute = silent(root, job, s, now)
                if in_window:
                    _quiet_job(check, job)
                    check['reason'] = 'existing_job'
            except ValueError:
                pass                   # another handoff or refresh took this break
    if job.get('automatic') and job.get('phase') in ('due', 'requested', 'ready'):
        if board.paused(root):
            return defer(root, job, 'A pause holds the automatic move.')
        if board.program_mode(root) != 'auto':
            return defer(root, job, 'The project has pinned its program.')
        held = usage.paused().get(str(root), {})
        if job.get('automatic_kind') == 'spent':
            if held.get('provider') != s['provider']:
                return defer(root, job, 'The week no longer holds the project.')
            if held.get('moving') != job['move_to']:
                return defer(root, job, 'Another held-week move has priority.')
        elif held:
            return defer(root, job, 'A usage pause holds the move.')
        elif not choice or choice['to'] != job['move_to']:
            return defer(root, job, 'This lead is no longer selected for a pace move.')
        elif reasons := lead_moves.bad_times(root, s['provider'], job['move_to'], now, name=seat(root)):
            return waiting(root, job, '; '.join(reasons))
    if throttled:
        blocked('throttled', throttled)
        if job.get('move_to'):
            return waiting(root, job, throttled)
        return
    if mute:
        return _unasked(root, job, s, mute)          # R189, out of room: moved with no call to the program it leaves
    if job.get('phase') not in ('due', 'ready'):
        return
    if unfinished:
        blocked_on_turn(unfinished, snap)
        return waiting(root, job, unfinished)
    snap = transcript(s)
    try:
        tail(snap, budget, source=s['path'])
    except ValueError as err:
        blocked_on_turn(str(err), snap)
        # a closed topic waits for the turn that closed it, and any after it, to end; a refresh still due, for the turn
        # that has just begun
        if (job.get('phase') == 'due' and not job.get('move_to')) or (
                job.get('phase') == 'ready' and (carry_finishing(job, snap) or job.get('closed'))):
            return waiting(root, job, str(err))
        defer(root, job, str(err))
        return
    from . import continuation
    if not continuation.hold(root, reason='context refresh'):
        blocked('continuation_busy')
        defer(root, job, 'Native work did not stop; refresh postponed.')
        return
    why = []
    safety = {} if in_window else None
    if not (safe(root, why, safety) if in_window else safe(root, why)):
        if safety is not None:
            blocked(safety.pop('reason', 'console_busy'), why[0] if why else None, **safety)
        return waiting(root, job, why[0] if why else 'The console was not free.')
    if job.get('move_to') and job.get('phase') == 'ready' and work.of(root, name=seat(root)).with_console:
        blocked('console_work', 'Work running with the console must finish before the move.')
        return waiting(root, job, 'Work running with the console must finish before the move.')
    action, ident = None, job['id']
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        if job.get('id') != ident or job.get('phase') not in ('due', 'ready'):
            blocked('job_changed')
            return
        snap = transcript(s)
        try:
            recent = tail(snap, min(budget, restoration_budget(job.get('carry') or '', root)), source=s['path'])
        except ValueError as err:
            blocked_on_turn(str(err), snap)
            job.update(phase='deferred', reason=str(err))
            st['retry_after'] = now + COOLDOWN
            log(root, job, 'deferred', str(err))
        else:
            if job['phase'] == 'due' or (job.get('closed') and not job.get('has_open')):
                action = 'carry'
            else:
                action = 'move' if job.get('move_to') else 'compact'
            job.pop('waiting', None)
            job.update(tail=recent, asked=now, phase=dict(carry='requested', move='moving').get(action, 'compacting'))
        atomic_json(file(root), st)
    if action and not (safe(root, details=safety) if in_window else safe(root)):
        if safety is not None:
            blocked(safety.pop('reason', 'console_busy'), 'Input became busy before dispatch.', **safety)
        defer(root, job, 'Input became busy before dispatch; refresh postponed.')
        return
    if action:
        snap = transcript(s)
        try:
            tail(snap, budget, source=s['path'])
        except ValueError as err:
            blocked_on_turn(str(err), snap)
            defer(root, job, str(err))
            return
    if action == 'move':
        return _move(root, job, s)
    if action == 'carry':
        if job.get('closed'):
            request = ('In your own words, give each still-open topic, where it stands and its open question. '
                       f'Use up to {OPEN_BUDGET:,} UTF-8 bytes, or write "nothing open".')
        else:
            opened, closed = ((2_000, MOVE_CARRY_BUDGET - 2_000) if job.get('move_to')
                              else (OPEN_BUDGET, CLOSED_BUDGET))
            request = ('Write one line per topic that ended and has not been closed, saying what it settled or where '
                       'it was parked. Then cover each still-open topic in your own words, giving where it stands and '
                       'its open question. Keep unfinished intent, constraints, permissions and uncertain outcomes '
                       'that the current Vision, roadmap, notes and gates do not hold. Give open topics most of the reply. '
                       f'Use up to {opened:,} UTF-8 bytes for open topics and {closed:,} for closing lines. '
                       f'Put "{OPEN_HEADING}" first, with your open topics (or "nothing open"), '
                       f'followed by "{CLOSED_HEADING}" and the closing lines.')
            if job.get('move_to'):
                request += (' Include completed actions the next agent should avoid repeating, and rejected approaches '
                            'with their reasons. Stay under 350 words.')
        prompt = (f'[colony] Context carry-over ({job["id"]}). {request} Do not redo work. Reply only inside '
                  f'<colony-carry id="{job["id"]}">...</colony-carry>. Colony records it before refreshing context.')
        if not console.type_into(seat(root), prompt):
            defer(root, job, 'Carry-over request was not sent; refresh postponed.')
            blocked('dispatch_failed')
        elif in_window and check.get('reason') != 'existing_job' and job['reason'] == 'quiet before its cache runs out':
            check.update(outcome='dispatched', reason='quiet_refresh', job_id=job['id'], phase=job['phase'])
    elif action == 'compact':
        dispatched = False
        try:
            if s['provider'] == 'codex':
                from . import codex_remote
                from .codex_rpc import Client
                socket = codex_remote.socket_for(codex_remote.home_for(root))
                if socket.exists():
                    with Client(socket) as client:
                        thread = client.call('thread/read', dict(threadId=s['id'], includeTurns=False))['thread']
                        if thread['status']['type'] != 'idle':
                            raise ValueError('App thread is busy; refresh postponed.')
                        dispatched = True
                        client.call('thread/compact/start', dict(threadId=s['id']))
                    return
            dispatched = True
            command = '/compact ' + FOCUS if s['provider'] == 'claude' else '/compact'
            if not console.type_into(seat(root), command):
                dispatched = False
                raise ValueError('The input is now busy; refresh postponed.')
        except Exception as err:
            defer(root, job, str(err), unknown=dispatched)


def move(root, to, *, automatic=None, automatic_kind='pace', requested=None, person=True):
    """Move the project's own agent to another program at a break (R189): its agent writes a
    carry-over; then its console stops, the project's program becomes `to`, and that program starts a
    fresh conversation that takes the carry-over and recent exchanges at its first prompt. person: they asked for it,
    as every move from the board is, so a lower score doesn't hold it."""
    from . import pool, usage
    to = providers.key(providers.get(to, strict=True))
    s = session(root)
    if not s or s['provider'] == to:
        raise ValueError(f"it already runs on {providers.get(to).label}" if s else 'no conversation of its yet')
    why = pool.agent_room(to, root)
    if why:
        raise ValueError(f'{providers.get(to).label} has no room for it: {why}')
    if not automatic:
        target, why = usage.lead_match(root, to, requested=requested, person=person)
        if not target:
            raise ValueError(why)
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        due_refresh = automatic and job.get('phase') == 'due' and not job.get('move_to')
        if not due_refresh and job.get('phase') in LIVE + ('moving',):
            raise ValueError('a refresh is already under way; move it once that is done')
        st['job'] = dict(id=secrets.token_hex(8), session=s['id'], phase='due', reason=f'move to {to}', move_to=to,
                         before=transcript(s)['tokens'])
        if automatic:
            st['job']['automatic'] = automatic
            st['job']['automatic_kind'] = automatic_kind
            if due_refresh:
                st['job']['refresh_due'] = True
        else:
            st['job']['person'] = person
            if requested is not None:
                st['job']['requested_pick'] = requested
        st.pop('retry_after', None)
        atomic_json(file(root), st)
    return st['job']


def silent(root, job, s, now):
    """Why the program a move leaves can't be asked for its carry-over (R189, "Out of room"), or None: a window of its
    usage is spent, its credit stop is in effect, or it never sent the carry-over when asked while usage-paused.
    Only what colony already knows; nothing is sent to find out."""
    from . import usage
    if not job.get('move_to') or job.get('phase') not in ('due', 'requested', 'ready'):
        return None
    key, label = s['provider'], providers.get(s['provider']).label
    if not (usage.on_credits(key) and usage.credits_setting() == 'use'):
        for window, v in usage.read(key, raw=True).items():
            if (v.get('used') or 0) >= 100 and not (v.get('resets_at') and v['resets_at'] <= now):
                return f"{label}'s {window} usage limit is spent ({v['used']:g}%): it answers no call until it resets"
    if why := usage.turn_hold(root, key=key, now=now):
        return why
    if (job['phase'] == 'requested' and now - job.get('asked', now) > TIMEOUT
            and (usage.paused().get(str(root)) or {}).get('provider') == key):
        return f'{label}, held at its usage limit, sent no carry-over in the {TIMEOUT // 60} minutes after it was asked'
    return None


def _short(text, cap=140):
    text = ' '.join(str(text).split())
    return text if len(text.encode()) <= cap else _cut(text, cap - 3).rstrip() + '…'


def open_work(root, cap=1_200):
    """Other open work for an unasked move: items, unanswered questions, notes and mail."""
    from . import mail
    groups = [('In progress', [f"{i} {_short(it.get('text', ''))}" for i, it in board.items(board.roadmap(root)).items()
                               if it.get('state') == 'doing']),
              ('Asked of the person in the console, unanswered', [_short(a.get('question') or a['text'])
                                                                   for a in board.asks(root)]),
              ('Notes not yet acted on', [f"{n['id']} ({'handed over' if n['delivered_at'] else 'not yet handed over'}"
                                          f"): {_short(n['text'], 100)}" for n in board.open_notes(root)]),
              ('Mail asking for your answer', [f"{m['id']} from {m.get('from')}" for m in mail.unanswered(root)])]
    lines = [f'- {what}: ' + '; '.join(xs) for what, xs in groups if xs]
    text = '\n'.join(lines) or '- Nothing open.'
    return text if len(text.encode()) <= cap else _cut(text, cap - 80) + '… (more: colony notes, and the board)'


def move_details(root, written=None, *, carry=''):
    """Include completed work too: a move can wait hours after the carry was written."""
    from . import hand, mail, wakes
    gates = board.gates(root)
    lines = []
    if written:
        # Board stamps have second precision. Include a decision in the carry's own second.
        answered = sorted((g for g in gates if (g.get('answered_at') or '') >= written),
                          key=lambda g: g['answered_at'], reverse=True)
        handled = [n for n in board.notes(root) if (n.get('addressed_at') or '') >= written]
        handled.sort(key=lambda n: n['addressed_at'], reverse=True)
        sent = [m for m in reversed(mail.messages(root)) if m['at'] >= written
                and m.get('source_root') == str(root)]
        updates = [
            ('Decisions', [f"{g['id']} ({g['answered_by']}): {_short(g['question'], 80)} {_short(g['answer'], 400)}"
                           for g in answered], 650),
            ('Notes acted on', [f"{n['id']}: {_short(n['reply'], 240)}" for n in handled], 350),
            ('Outgoing mail', [f"{m['id']} to {m['to']} ({m['delivery']['status']})" for m in sent], 300),
        ]
        for label, entries, cap in updates:
            if entries:
                lines.append(f'- {label} ({len(entries)}): ' + _short('; '.join(entries), cap))
        if lines:
            lines.insert(0, 'Updates since the carry was written take precedence. Read any shortened records in full before acting.')
    # A lead can record an obsolete pause even before writing its carry. Include terminal
    # states too, since a finished helper disappears from the running list.
    statuses = {}
    for ident in dict.fromkeys(re.findall(r'\bh[0-9a-f]{8}\b', carry)):
        record = read(hand.folder(root) / f'{ident}.json')
        if isinstance(record, dict) and record.get('id') == ident and record.get('state'):
            statuses[ident] = record['state']
    if statuses:
        current = ', '.join(f'{ident} {state}' for ident, state in statuses.items())
        lines.append('- Helper status at departure overrides earlier descriptions: ' + _short(current, 350))
    groups = [
        ('Running helper jobs', [f"{j['id']} {_short(j.get('description') or j.get('tier', ''))}"
                                 for j in work.of(root).handed_jobs if j['id'] not in statuses], 'colony jobs'),
        ('Open decisions', [f"{g['id']}: {_short(g['question'])}" for g in gates if board.due(g)], 'board Inbox'),
        ('Pending wakes', [f"{w['id']} {wakes.when(w)} {_short(w['why'], 80)}" for w in wakes.waiting(root)],
         'colony wake --list'),
    ]
    for label, entries, where in groups:
        if entries:
            text = '; '.join(entries)
            more = f' (see {where})' if len(text.encode()) > 300 else ''
            lines.append(f'- {label}: ' + _short(text, 300) + more)
    lines.append('- The old console closed. Check job status and logs before restarting anything. '
                 'Honor existing holds and safety stops. A handoff does not clear them.')
    return '\n'.join(lines)


def unasked_carry(root, s, saved, why):
    """The carry-over colony writes for a move whose program can't be asked (R189): the last one its agent wrote in
    that conversation, the work colony's records hold open, and plainly, what may have been cut off in flight."""
    label = providers.get(s['provider']).label
    return (f'[Written by colony, not by the agent, who could not be asked for one: {why}.]\n'
            + (f"The last carry-over the agent wrote in that conversation ({saved.get('at') or 'time unknown'}):\n"
               f"{saved['text']}\n" if saved.get('text') else 'The agent wrote no carry-over in that conversation.\n')
            + "Open in colony's records now:\n" + open_work(root) + '\n'
            + f'What may have been cut off in flight: whatever the agent began after that carry-over and the exchanges '
            f'below do not show finished (a command or test run, a helper, a commit or push, a message sent) may have '
            f'finished, half-finished or never run when {label} stopped answering. Check where each stands before '
            'repeating or assuming it: git status and git log, colony jobs, the notes and mail on the board.')


def unanswered_tail(snapshot, budget, source):
    """The latest exchanges, as at a refresh, though the last turn never completed: its program stopped answering.
    The exchange left without its end is kept too (the person's message waiting, it may be), marked as such."""
    exchanges = snapshot['exchanges']
    if not exchanges:
        return tail(snapshot, budget, source=source)
    # Dec 10: a spent week dropped "Do not send the invoice" when another unanswered message followed it.
    # Give the whole unanswered run first claim on the budget before adding earlier history.
    split = len(exchanges)
    while split and not any(m['role'] == 'assistant' for m in exchanges[split - 1]):
        split -= 1
    if split == len(exchanges) and not (snapshot.get('turn') or snapshot.get('pending')):
        return tail(snapshot, budget, source=source)
    if len(exchanges) - split > 1:
        mark = dict(role='trimmed', text=f'[colony: {len(exchanges) - split} consecutive user messages went unanswered '
                                         'when the program stopped answering; their requests may be unfinished]')
    else:
        mark = dict(role='trimmed', text='[colony: the exchange above had not completed when its program stopped answering; '
                                         'what it asked for may not have been done, or done only in part]')
    room = budget - len(mark['text'].encode()) - 64
    kept = [m for exchange in exchanges[split:] for m in exchange]
    cost = sum(len(m['text'].encode()) + 64 for m in kept)
    if cost > room:
        return trim(kept, room, source) + [mark]
    try:
        earlier = tail(dict(snapshot, exchanges=exchanges[:split]), room - cost, skip_pending=True, source=source)
    except ValueError:
        earlier = []  # Too little room to trim the optional earlier history.
    return earlier + kept + [mark]


def _unasked(root, job, s, why):
    """R189's move off a program that answers no call: no carry-over is asked of it, and nothing typed into its
    console, so what waits to be delivered (the person's message) holds nothing: it reaches the new session at its
    first prompt. What a move waits for still holds it: the person at its console, a turn at work, what runs out of
    sight, a native goal not stopped."""
    from . import continuation, throttle
    name = seat(root)
    if throttle.reason(root) or console.attached(name) or console.drafting(name):
        return
    if console.running(name) and console.snapshot(root, name=name, lines=1)['state'] == 'working':
        return
    if work.of(root, name=name).with_console:
        return
    if not continuation.hold(root, reason='context refresh'):
        return defer(root, job, 'Native work did not stop; move postponed.')
    snap = transcript(s)
    with locked(root):
        st = read(file(root))
        job = st.get('job') or {}
        if job.get('phase') not in ('due', 'requested', 'ready') or not job.get('move_to'):
            return
        if job['phase'] == 'ready' and job.get('carry'):
            carry = job['carry']                            # its own, written just before its program stopped
        else:
            saved = carries(st).get(s['id']) or {}
            carry = unasked_carry(root, s, saved, why)
            job.update(written=board.now(), unasked=why, saved_at=saved.get('at'))
        try:
            recent = unanswered_tail(snap, restoration_budget(carry, root), s['path'])
        except ValueError as err:
            recent, job['tail_deferred'] = [], str(err)
        job.update(carry=carry, tail=recent, source=s['path'], asked=time.time(), phase='moving')
        atomic_json(file(root), st)
    return _move(root, job, s)


def _move(root, job, s):
    from . import lead_moves, pool, selection, usage
    to = job['move_to']
    kind = job.get('automatic_kind', 'pace')
    now = time.time()
    if providers.key(providers.of(root)) != s['provider']:
        return defer(root, job, 'The source program changed during the handoff.')
    why = pool.agent_room(to, root)  # A week can fill while the carry is written.
    if why:
        return defer(root, job, f'{providers.get(to).label} has no room for it now: {why}')
    # Recheck the launch pair after the carry. Both automatic paths go through lead_match too.
    if job.get('automatic'):
        if kind == 'spent':
            held = usage.paused().get(str(root), {})
            if held.get('moving') != to or now - usage.last_spent() < usage.SPENT_INTERVAL:
                return defer(root, job, 'Another held-week move has priority.')
            target, why = usage.elsewhere(root, held, now)
        else:
            back = lead_moves.homeward(root, now) if kind == 'return' else {}
            if (back or lead_moves.selected(root, now)).get('to') != to:
                return defer(root, job, 'This lead is no longer selected for the move.')
            if reasons := lead_moves.bad_times(root, s['provider'], to, now, name=seat(root)):
                return waiting(root, job, '; '.join(reasons), moving=True)
            target, why = (back['to'], back['reason']) if back else usage.pace_move(root, now)
        if target != to:
            return defer(root, job, f'Automatic move deferred: {why}')
    else:
        target, why = usage.lead_match(root, to, requested=job.get('requested_pick'), person=job.get('person', False))
        if target != to:
            return defer(root, job, f'Move deferred: {why}')
    changes = {'provider': to}
    own = board.project_settings(root)[1]
    if 'requested_pick' in job:
        changes.update(job['requested_pick'])
    elif own.get('model') and not selection.concrete(to, own):
        changes.update(model=None, effort=None)
    reason = f"from {providers.get(s['provider']).label} to {providers.get(to).label}"
    if job.get('automatic'):
        reason += f" ({job['automatic']})" if kind in ('spent', 'return') else f" by pace ({job['automatic']})"
    if 'requested_pick' not in job and 'model' in changes:
        reason += f". Using the destination's main pick because it cannot run {own['model']}"
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('phase') != 'moving' or current.get('id') != job['id'] or current.get('move_to') != to:
            return
        job = current
        original = carry = job.get('carry') or ''
        details = move_details(root, job.get('saved_at') or job.get('written'), carry=carry)
        saved = carries(st).get(s['id'], {}).get('topics') or {}
        if not job.get('unasked') and saved.get('closed'):
            opened, _, closed = carry.partition('\n' + CLOSED_HEADING + '\n')
            lines = dict.fromkeys((closed + '\n' + saved['closed']).strip().splitlines())
            carry = opened.rstrip() + '\n\n' + CLOSED_HEADING + '\n' + '\n'.join(lines)
        cap = OUTPUT_BUDGET - RESTORATION_OVERHEAD - len(details.encode()) - 2 - len(clipboard_carry(root).encode())
        if len(carry.encode()) > cap:
            carry = _cut(carry, cap - 3) + '…'
        job['carry'] = carry + '\n\n' + details
        snap = transcript(s)
        _, window = occupancy(root, s, snap)
        budget = min(restoration_budget(job['carry'], root), int((window or 200_000) * .08))
        try:
            job['tail'] = (unanswered_tail(snap, budget, s['path']) if job.get('unasked')
                           else tail(snap, budget, source=s['path']))
        except ValueError as err:
            job.update(tail=[], tail_deferred=str(err), source=s['path'])
        # Keep a durable launch request before changing settings. Only the destination transcript
        # confirms a landing. An interrupted deployment can be retried without repeating a turn.
        job.update(from_session=s['id'], from_provider=s['provider'],
                   landing=dict(kind=kind if job.get('automatic') else 'hand', reason=reason),
                   launch=dict(changes=changes, original=original, departing=console.departing_processes(seat(root))))
        atomic_json(file(root), st)
    _launch_move(root, job)


def _retry_move(root, job, why):
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('id') == job['id'] and current.get('phase') == 'moving':
            current.update(phase='ready', waiting=why)
            if launch := current.pop('launch', None):
                current['carry'] = launch['original']
                for key in ('landing', 'from_provider', 'from_session'):
                    current.pop(key, None)
            atomic_json(file(root), st)


def _launch_move(root, job):
    source, to = job['from_provider'], job['move_to']
    launch = job['launch']
    if providers.key(program(root)) == source:
        if not providers.get(source).hibernate(root):
            return _retry_move(root, job, 'The outgoing program still has a busy host.')
        console.forget_conversation(root, to)
        board.project_settings(root, launch['changes'])
    if providers.key(program(root)) != to:
        return
    board.deploy(root)
    if console.reload(root, departing=launch['departing']) is None:
        return
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('id') != job['id'] or current.get('phase') != 'moving':
            return
        current.pop('launch', None)
        current.update(phase='moved', moved_at=time.time())
        atomic_json(file(root), st)
    first_word(root)


def waiting(root, job, why, *, moving=False):
    """A refresh due or ready waits, and why, in the history: one line as it starts to wait on something, not one
    each tick (R230: refreshes waited unlogged, ten minutes to nine hours, past the size they were due at)."""
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('id') != job.get('id'):
            return
        if moving and current.get('phase') == 'moving':
            current['phase'] = 'ready'
        elif current.get('phase') not in ('due', 'requested', 'ready') or current.get('waiting') == why:
            return
        current['waiting'] = why
        log(root, current, 'waiting', why)
        atomic_json(file(root), st)


def defer(root, job, reason, unknown=False):
    with locked(root):
        st = read(file(root))
        current = st.get('job') or {}
        if current.get('id') == job['id'] and current.get('phase') in ('due', 'ready', 'compacting', 'requested', 'moving'):
            current.update(phase='unknown' if unknown else 'deferred', reason=reason)
            st['retry_after'] = time.time() + COOLDOWN
            log(root, current, current['phase'], reason)
            atomic_json(file(root), st)


def tick_all():
    """Every project's look. One that fails unexpectedly is passed over so the others get theirs; the first such error
    is returned, for the watcher to report once its pass is through."""
    failed = None
    roots = board.projects()
    present = set(roots)
    for observations in (_quiet_windows, _quiet_errors):
        for gone in observations.keys() - present:
            del observations[gone]
    for root in roots:
        try:
            tick(root)
        except (OSError, ValueError, KeyError):
            continue
        except Exception as err:
            err.add_note(f"in the project {root}")
            failed = failed or err
    return failed

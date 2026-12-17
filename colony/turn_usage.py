"""Provider transcript readers for finished turns. Only usage and identity leave these readers."""
import json

from .providers import _newest_first, _stamp


def _records(path, tags):
    """Read backwards so an old, long rollout costs only the tail the sample needs."""
    for raw in _newest_first(path, most=path.stat().st_size):
        if not any(tag in raw for tag in tags):
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def claude_start(path):
    """PROVIDER: read back to the prompt, skipping tool results within the turn."""
    saw_reply = False
    for entry in _records(path, (b'"assistant"', b'"user"', b'"turn_duration"')):
        kind = entry.get("type")
        if kind == "assistant":
            saw_reply = True
        if saw_reply and kind == "system" and entry.get("subtype") == "turn_duration":
            break                       # no prompt in this turn
        if kind != "user" or entry.get("isMeta") or entry.get("isCompactSummary"):
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str) or (isinstance(content, list) and any(
                isinstance(c, dict) and c.get("type") == "text" for c in content)):
            return _stamp(entry)
    return 0


def codex_start(path, turn_id):
    """PROVIDER: native continuation starts a task without a new user prompt."""
    for entry in _records(path, (b'"task_started"',)):
        payload = entry.get("payload") or {}
        if (entry.get("type") == "event_msg" and payload.get("type") == "task_started"
                and (not turn_id or turn_id == payload.get("turn_id"))):
            return _stamp(entry)
    return 0


def _sum(counts, extra):
    for i, value in enumerate(extra):
        counts[i] += max(0, int(value or 0))


def _add(totals, pair, counts):
    if any(counts):
        _sum(totals.setdefault(pair, [0, 0, 0, 0]), counts)


def claude(path, fallback_effort=None, fallback_model=None):
    """PROVIDER: Claude's prompt and tool results are both user records. Only a prompt starts a new turn."""
    usage, seen = {}, set()
    ended, ident = 0, None
    for entry in _records(path, (b'"assistant"', b'"user"', b'"turn_duration"')):
        kind, msg = entry.get("type"), entry.get("message") or {}
        if kind == "system" and entry.get("subtype") == "turn_duration":
            # The duration follows the finished turn, including old records with no terminal stop reason.
            if usage and ended:
                yield ended, ident or (path.name, ended), usage
                usage, seen, ident = {}, set(), None
            ended = _stamp(entry)
        elif kind == "user" and not entry.get("isMeta") and not entry.get("isCompactSummary"):
            content = msg.get("content")
            if isinstance(content, list) and any(c.get("type") == "tool_result" for c in content if isinstance(c, dict)):
                continue
            if isinstance(content, list):
                content = next((c.get("text") for c in content if isinstance(c, dict) and c.get("type") == "text"), "")
            if isinstance(content, str) and content.startswith("[Request interrupted by user"):
                ended = ended or _stamp(entry)
                continue
            if usage and ended:
                yield ended, ident or (path.name, ended), usage
            usage, seen, ended, ident = {}, set(), 0, None
        elif kind == "assistant":
            counts, mid = msg.get("usage"), msg.get("id")
            model = msg.get("model") or fallback_model
            if not counts or not mid or mid in seen or model == "<synthetic>":
                continue
            seen.add(mid)
            ident = ident or mid
            if msg.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens", "refusal"):
                ended = ended or _stamp(entry)
            effort = entry.get("perTurnEffort") or entry.get("effort") or fallback_effort
            _add(usage, (model, effort), (counts.get("input_tokens"), counts.get("cache_read_input_tokens"),
                                         counts.get("cache_creation_input_tokens"), counts.get("output_tokens")))
    if usage and ended:
        yield ended, ident or (path.name, ended), usage


_CODEX_TAGS = tuple(tag.encode() for tag in ('"turn_context"', '"task_started"', '"task_complete"',
                                             '"turn_aborted"', '"token_count"'))


def _codex_records(path):
    """PROVIDER: keep the first chronological count for a running total, even when its repeat is in a later turn."""
    held, total, marks = None, None, []
    for entry in _records(path, _CODEX_TAGS):
        payload = entry.get("payload") or {}
        kind = payload.get("type") if entry.get("type") == "event_msg" else entry.get("type")
        if kind == "token_count":
            info = payload.get("info") or {}
            counts = info.get("last_token_usage")
            if not counts:
                continue
            running = (info.get("total_token_usage") or {}).get("total_tokens")
            if held is not None and (running is None or running != total):
                yield "count", held, 0
            yield from marks
            held, total, marks = counts, running, []
        elif kind in ("turn_context", "task_started", "task_complete", "turn_aborted"):
            mark = kind, payload, _stamp(entry)
            if held is None:
                yield mark
            else:
                marks.append(mark)
    if held is not None:
        yield "count", held, 0
    yield from marks


def codex(path, fallback_effort=None, fallback_model=None):
    """PROVIDER: a Codex turn closes explicitly. Its context names the model and effort for the calls after it."""
    ended, ident, usage, pending = 0, None, {}, [0, 0, 0, 0]
    for kind, payload, at in _codex_records(path):
        if kind in ("task_complete", "turn_aborted"):
            ended, ident, usage, pending = at, payload.get("turn_id"), {}, [0, 0, 0, 0]
        elif ended and kind == "count":
            cached = payload.get("cached_input_tokens") or 0
            _sum(pending, ((payload.get("input_tokens") or 0) - cached, cached,
                           payload.get("cache_write_input_tokens"), payload.get("output_tokens")))
        elif ended and kind == "turn_context":
            _add(usage, (payload.get("model") or fallback_model, payload.get("effort") or fallback_effort), pending)
            pending = [0, 0, 0, 0]
        elif kind == "task_started":
            if ended and (not ident or not payload.get("turn_id") or ident == payload["turn_id"]):
                _add(usage, (fallback_model, fallback_effort), pending)
                if usage:
                    yield ended, ident or (path.name, ended), usage
            ended = 0

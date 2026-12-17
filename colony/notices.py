"""The bands and notices for changes to a project's pace."""
import time
import urllib.parse
from pathlib import Path

from . import board, providers, throttle, turbo, usage
from .board import e

TELL = (("each", "Each time"), ("tell-project", "Not for this project until the reset"),
        ("tell-all", "Not for any project until the reset"), ("never", "Never"))
KINDS = {"turbo": "Turbo", "throttle": "Throttle"}


def silences(settings, kind, now):
    return {scope: end for scope, end in settings["notice_silences"].get(kind, {}).items()
            if end is None or end > now}


def hours(h):
    return f"{h:.1f}" if h < 10 else f"{h:.0f}"


def versus(a, b):
    return ">" if a > b else "<" if a < b else "="


def gauge_row(kind, label, used, expected, *, early=None, line=None, accent=None):
    # Throttle's bar needs only the use and the forecast (a band said both weeks and drew one, Dec 16); its caption
    # writes out the comparisons that hold the week, so each bar shows why it counts
    if used is None or (kind == "throttle" and early is None) or (kind != "throttle" and expected is None):
        return ""
    if kind == "throttle":
        pace = f" {versus(round(used), round(expected))} {expected:.0f}% expected" if expected is not None else ""
        runs = f"runs out {hours(early)} h early"
        if line is not None:
            sign = "=" if hours(early) == hours(line) else versus(early, line)
            runs += f" {sign} {hours(line)} h line"
        caption = f"{used:g}% used{pace} · {runs}"
    else:
        gap = (f"{used - expected:.0f} points ahead of pace" if expected - used < 0 else
               f"{expected - used:.0f} points of room")
        caption = f"{used:g}% used · {expected:.0f}% expected by now · {gap}"
    fill = max(0, min(100, used))
    marks = ""
    if expected is not None:
        tick = max(0, min(100, expected))
        gap_class = "g-gap over-used" if fill > tick else "g-gap"
        marks = (f"<span class='{gap_class}' style='left:{min(fill, tick):g}%;width:{abs(tick - fill):g}%'></span>"
                 f"<span class='g-tick' style='left:{tick:g}%'></span>")
    # the bar takes its provider's colour; the band around it keeps Turbo and Throttle's own
    tint = f" style='--prov:{e(accent)}'" if accent else ""
    return (f"<span class='g-row'{tint}><span>{e(label)}</span><span class='g-bar' aria-hidden='true'>"
            f"<span class='g-used' style='width:{fill:g}%'></span>{marks}</span>"
            f"<span class='g-cap'>{e(caption)}</span></span>")


def notice_state(settings, kind, scope, episode, now):
    muted = silences(settings, kind, now)
    tell = (("never" if muted[""] is None else "tell-all") if "" in muted else
            "tell-project" if scope in muted else "each")
    answered = episode in settings["notice_answers"].get(kind, {}).get(scope, {})
    return tell, tell == "each" and not answered


def tile(kind, root, view, episode, tell, title, facts, choices):
    acts = "".join(f"<button name='choice' value='{e(code)}'{' class=main' if i == 0 else ''}>{e(label)}</button>"
                   for i, (code, label) in enumerate(choices))
    asks = "".join(f"<button name='choice' value='{code}' aria-pressed='{str(tell == code).lower()}'>{e(label)}</button>"
                   for code, label in TELL)
    fields = "".join(f"<input type='hidden' name='{k}' value='{e(v)}'>" for k, v in
                     (("kind", kind), ("project", root), ("view", view), ("episode", episode)))
    return (f"<div class='notice-tile'><h3>{e(title)}</h3><ul>" + "".join(f"<li>{e(fact)}</li>" for fact in facts)
            + f"</ul><form method='post' action='/work-notice'>{fields}<div class='notice-label'>This time</div>"
              f"<div class='notice-choices'>{acts}</div><div class='notice-label'>Tell me</div>"
              f"<div class='notice-choices'>{asks}</div></form></div>")


def band(kind, *, episode, what, until, gauge_rows, choices_tile, opened, foot=False):
    """The header's tile opens automatically until answered or silenced."""
    gauge = f"<span class='gauge'>{gauge_rows}</span>" if gauge_rows else ""
    anchor = f"notice-{kind}" + ("-foot" if foot else "")
    return (f"<details class='work-notice {e(kind)}' data-episode='{e(episode)}'"
            f" data-auto-open='{str(opened).lower()}' id='{anchor}'{' open' if opened else ''}>"
            f"<summary><span class='notice-tag'>{e(KINDS[kind].upper())}</span><span class='notice-what'>{e(what)}</span>"
            f"<span class='notice-more'>{until} <span class='notice-caret' aria-hidden='true'>▾</span></span>{gauge}</summary>"
            f"{choices_tile}</details>")


def turbo_episode(key, pace):
    return f"{key}:{pace.get('episode') or pace.get('since') or pace['resets_at']}"


def turbo_band(root, view, settings, now):
    active = turbo.project_status(root, turbo.load(), settings, now)
    if not active:
        return ""
    key, pace, want = active
    label, project = providers.get(key).label, board.name_of(root)
    reset = pace["resets_at"]
    what = (f"{label} has spare capacity" if pace.get("early") else f"{label} is in its last stretch"
            if pace.get("stretch") else f"{label} is behind pace")
    used = (f"{label} has used {pace['used']:g}% of its week." if pace.get("used") is not None else
            f"{label}'s weekly usage is unavailable.")
    if pace.get("early"):
        used += " Its week is marked for a reset as soon as it is used up."
    elif pace.get("forecast") is not None:
        used += f" At its recent rate it is on course for {min(pace['forecast'], 100):g}% by the reset."
        if pace.get("hold"):
            used += " Turbo is waking no new work while the week is on course to run out early."
    elif pace.get("expected") is not None:
        used += f" {pace['expected']:.0f}% is expected by now. On day {pace['day']}, Turbo starts at {pace['threshold']} points behind pace and stays on until the week catches up."
    work = ", ".join(f"research on {want[k]}" if k == "research" else turbo.WORDS[k] for k in want)
    episode = turbo_episode(key, pace)
    tell, opened = notice_state(settings, "turbo", str(root), episode, now)
    choices = (("fine", "Fine"), ("off-until", f"Off until the reset ({time.strftime('%a %b %-d', time.localtime(reset))})"),
               ("off-project", "Off for this project"), ("off-program", f"Off for {label} everywhere"))
    choices_tile = tile("turbo", root, view, episode, tell, f"Turbo: {project} is turned up",
                        (used, f"Until its reset on {usage.when(reset)}, this project is turned up for {work}."), choices)
    return band("turbo", episode=episode, what=f"{what}: this project is turned up", until=e(f"until {turbo.stamp(reset)}"),
                gauge_rows=gauge_row("turbo", label, pace.get("used"), pace.get("expected"),
                                     accent=providers.get(key).accent),
                choices_tile=choices_tile, opened=opened)


def turbo_feedback(root, settings, now, result, program):
    """The way back, alongside the heading after an off choice removes the band."""
    if result == "off-project" and not turbo.options(root)["turbo_enabled"]:
        msg = "Turbo is off for this project."
        link, where = board.project_url(root) + "&settings=turbo#project-turbo", "Project Settings › Turbo"
    elif program in providers.PROVIDERS:
        label = providers.get(program).label
        if result == "off-until" and (until := turbo.off_until(program, settings, now)):
            msg = f"Turbo is off for {label} until {usage.when(until)}. It turns back on at the reset."
        elif result == "off-program" and not settings["turbo_by"].get(program, True):
            msg = f"Turbo is off for {label} on every project."
        else:
            return ""
        link, where = f"/settings#turbo-{program}", "Settings › Usage › Turbo"
    else:
        return ""
    return (f"<div class='work-notice turbo' id='notice-result'><div class='notice-tile' role='status'>{e(msg)} "
            f"Turn it back on in <a href='{e(link)}'>{e(where)}</a>.</div></div>")


def throttle_turn(hold):
    if hold and (at := hold.get("lift_at")):
        return f"next automatic turn about {usage.when(at)}"
    return ""


def countdown(lift_at, fallback="until the pace allows"):
    return f"<span data-lift-at='{e(lift_at or 0)}'>{e(fallback)}</span>"


def throttle_band(root, view, settings, now, hold, *, foot=False):
    if not hold:
        return ""
    project = board.name_of(root)
    facts, rows = [], []
    for key, w in hold["weeks"].items():
        label = providers.get(key).label
        rows.append(gauge_row("throttle", label, w.get("used"), w.get("expected"), early=w.get("early"),
                              line=w.get("line"), accent=providers.get(key).accent))
        if w.get("used") is None or w.get("early") is None:
            continue
        reset = usage.when(w["reset"])
        runout = (f"It has reached its limit, with {w['early']:.1f} h until its reset ({reset})."
                  if w["used"] >= 100 else
                  f"At the last {'three hours’' if w['recent'] else 'day’s'} pace, it would run out "
                  f"{usage.when(w['runs_out'])}, {w['early']:.1f} h before its reset ({reset}).")
        facts.append(f"{label} has used {w['used']:g}% of its week. {runout} Its line is {w['line']:.1f} h early.")
    weeks = len(hold["weeks"])
    if not foot and (turn := throttle_turn(hold)):
        facts.append(turn[0].upper() + turn[1:] + ".")
    facts += ["The line is one hour early for each day left until the reset, plus one hour.",
              "The time is an estimate if use stays low. Colony checks every minute. Your own messages go through at once."]
    date = time.strftime("%a %b %-d, %-I:%M %p", time.localtime(hold["reset"]))
    episode = hold["episode"]
    tell, opened = notice_state(settings, "throttle", str(root), episode, now)
    choices_tile = tile("throttle", root, view, episode, tell, f"Throttle · {project} waits between turns", facts,
                        (("run-now", "Let it run now"), ("off-until", f"Off until the reset ({date})"),
                         ("off-project", "Off for this project"), ("off-all", "Off everywhere")))
    if view == "inbox":
        return f"<div class='work-notice throttle'>{choices_tile}</div>"
    return band("throttle", episode=episode,
                what=("Both weeks would run out early" if weeks == 2 else
                      "All available weeks would run out early" if weeks > 2 else "Its week would run out early")
                     + " · waiting between turns",
                until=countdown(hold.get("lift_at"), "until the pace allows" if foot else
                                throttle_turn(hold) or "until the pace allows"),
                gauge_rows="".join(rows), choices_tile=choices_tile, opened=opened and not foot, foot=foot)


def bands(root, view, settings, now):
    """The bands, chat card and status line from the same recorded hold."""
    hold = throttle.project_status(root, throttle.load(), settings, now)
    return dict(work_bands=turbo_band(root, view, settings, now) + throttle_band(root, view, settings, now, hold),
                throttle_turn=(throttle_turn(hold) or "waiting between turns") if hold else "",
                throttle_lift_at=hold.get("lift_at") if hold else None,
                chat_throttle=throttle_band(root, view, settings, now, hold, foot=True) if view == "chat" else "")


def active_holds(roots, settings, now):
    state = throttle.load()
    return {root: hold for root in roots if str(root) in state.get("projects", {}) and root.is_dir()
            and (hold := throttle.project_status(root, state, settings, now))}


def pace_labels(root, state, settings, now, hold):
    labels = {}
    if hold:
        labels["throttle"] = "Throttle: " + (throttle_turn(hold) or "waiting between turns")
    if root.is_dir() and turbo.project_status(root, state, settings, now):
        labels["turbo"] = "Turbo on"
    return labels


def throttle_unread(holds, settings, now):
    return any(notice_state(settings, "throttle", str(root), hold["episode"], now)[1]
               for root, hold in holds.items())


def throttle_inbox(holds, settings, now):
    if not holds:
        return ""
    lift = min((h["lift_at"] for h in holds.values() if h.get("lift_at")), default=None)
    count = len(holds)
    summary = f"Throttle · {count} project{'s wait' if count != 1 else ' waits'}"
    if lift:
        summary += f" · {throttle_turn({'lift_at': lift})}"
    return (f"<details class='card inown' data-k='inbox-throttle'><summary>{e(summary)}</summary>"
            + "".join(throttle_band(root, "inbox", settings, now, hold) for root, hold in holds.items()) + "</details>")


def throttle_feedback(root, settings, now, result):
    link, where = "/settings#throttle", "Settings › Usage › Throttle"
    if result == "off-project" and not throttle.project_enabled(root):
        msg = "Throttle is off for this project."
        link, where = board.project_url(root) + "&settings=throttle#project-throttle", "Project Settings › Throttle"
    elif result == "off-until" and (until := throttle.off_until(settings, now)):
        msg = f"Throttle is off everywhere until {usage.when(until)}. It turns back on at the reset."
    elif result == "off-all" and not settings["throttle_enabled"]:
        msg = "Throttle is off for every project."
    elif result == "run-now" and throttle.load().get("run_until", {}).get(str(root), 0) > now:
        msg = ("The hold has lifted. A check at least six hours from when you let it run can hold it again "
               "if every week it can work on is still over the line.")
        link = ""
    else:
        return ""
    back = f" Turn it back on in <a href='{e(link)}'>{e(where)}</a>." if link else ""
    return (f"<div class='work-notice throttle' id='notice-result'><div class='notice-tile' role='status'>"
            f"{e(msg)}{back}</div></div>")


def answer(settings, kind, scope, episode, reset, choice, now):
    if choice in dict(TELL):
        muted = silences(settings, kind, now)
        if choice == "each":
            muted.pop(scope, None)
            muted.pop("", None)
        elif choice == "tell-project":
            muted[scope] = reset
        else:
            muted[""] = None if choice == "never" else reset
        settings["notice_silences"] = dict(settings["notice_silences"], **{kind: muted})
    by_project = dict(settings["notice_answers"].get(kind, {}))
    by_project[scope] = {ep: end for ep, end in by_project.get(scope, {}).items() if end > now}
    by_project[scope][episode] = reset
    settings["notice_answers"] = dict(settings["notice_answers"], **{kind: by_project})


def choose_turbo(reg, root, form, now):
    """Apply a Turbo choice to the submitted episode. Return feedback query fields."""
    choice = form.get("choice")
    settings = reg["settings"]
    if choice not in ("fine", "off-until", "off-project", "off-program", *dict(TELL)):
        raise ValueError("Unknown notice choice")
    active = turbo.project_status(root, turbo.load(), settings, now)
    if not active:
        return {}
    key, pace, _ = active
    if form.get("episode") != turbo_episode(key, pace):
        return {}
    reset = pace["resets_at"]
    if choice == "off-until":
        settings["turbo_until"] = dict(settings["turbo_until"], **{key: reset})
    elif choice == "off-project":
        board.project_settings(root, {"turbo_enabled": "off"})
        reg = board.registry()                      # project settings can migrate the registry on first save
        settings = reg["settings"]
    elif choice == "off-program":
        settings["turbo_by"] = dict(settings["turbo_by"], **{key: False})
    answer(settings, "turbo", str(root), form["episode"], reset, choice, now)
    board.save_registry(reg)
    return {"turbo_result": choice, "program": key} if choice.startswith("off-") else {}


def choose_throttle(reg, root, form, now):
    choice = form.get("choice")
    if choice not in ("run-now", "off-until", "off-project", "off-all", *dict(TELL)):
        raise ValueError("Unknown notice choice")
    settings = reg["settings"]
    hold = throttle.project_status(root, throttle.load(), settings, now)
    if not hold or form.get("episode") != hold["episode"]:
        return {}
    if choice == "run-now":
        if not throttle.let_run(root, hold["episode"], now):
            return {}
    elif choice == "off-until":
        settings["throttle_until"] = hold["reset"]
    elif choice == "off-project":
        board.project_settings(root, {"throttle_enabled": "off"})
        reg = board.registry()
        settings = reg["settings"]
    elif choice == "off-all":
        settings["throttle_enabled"] = False
    answer(settings, "throttle", str(root), hold["episode"], hold["reset"], choice, now)
    board.save_registry(reg)
    return {"throttle_result": choice} if choice not in dict(TELL) else {}


def project_post(reg, form):
    """Use the submitted project's path and episode, since the project list can change between taps."""
    kind = form.get("kind")
    chooser = {"turbo": choose_turbo, "throttle": choose_throttle}.get(kind)
    if chooser is None:
        raise ValueError("Unknown notice kind")
    root = next((p for p in board.projects(reg, adopt=False) if str(p) == form.get("project") and p.is_dir()), None)
    if root is None:
        raise ValueError("No such project")
    with board.board_lock("registry"):
        result = chooser(board.registry(), root, form, time.time())
    view = form.get("view")
    if view == "inbox":
        return "/inbox?tab=colony"
    anchor = "notice-result" if result else f"notice-{kind}"
    if view in ("chat", "console", "connections", "library", "roadmap", "showcase"):
        result["view"] = view
    params = "&" + urllib.parse.urlencode(result) if result else ""
    return f"{board.project_url(root)}{params}#{anchor}"


def settings_rows(settings, now):
    rows = []
    for kind, title in KINDS.items():
        for scope, end in silences(settings, kind, now).items():
            who = board.name_of(Path(scope)) if scope else "all projects"
            until = f"until {usage.when(end)}" if end else "until you turn them back on"
            rows.append(f"<li>{e(title)} for {e(who)} · {e(until)}"
                        "<form method='post' action='/work-notice/resume'>"
                        f"<input type='hidden' name='kind' value='{kind}'>"
                        f"<input type='hidden' name='project' value='{e(scope)}'>"
                        "<button class='quiet'>Turn notices back on</button></form></li>")
    return rows


def resume(kind, scope):
    with board.board_lock("registry"):
        reg = board.registry()
        by_kind = dict(reg["settings"]["notice_silences"])
        muted = silences(reg["settings"], kind, time.time())
        if scope in muted:
            del muted[scope]
            reg["settings"]["notice_silences"] = dict(by_kind, **{kind: muted})
            board.save_registry(reg)

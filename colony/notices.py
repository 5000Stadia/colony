"""The bands and notices for changes to a project's pace."""
import time
import urllib.parse
from pathlib import Path

from . import board, pool, providers, throttle, turbo, usage
from .board import e

TELL = (("each", "Each time"), ("tell-project", "Not for this project until the reset"),
        ("tell-all", "Not for any project until the reset"), ("never", "Never"))
KINDS = {"turbo": "Turbo", "throttle": "Throttle"}


def silences(settings, kind, now):
    return {scope: end for scope, end in settings["notice_silences"].get(kind, {}).items()
            if end is None or end > now}


def gauge_marks(used, expected):
    """The moving stripe between actual use and the even-pace tick."""
    fill, tick = (max(0, min(100, value)) for value in (used, expected))
    gap_class = "g-gap over-used" if fill > tick else "g-gap"
    return (f"<i class='{gap_class}' style='left:{min(fill, tick):g}%;width:{abs(tick - fill):g}%'></i>"
            f"<i class='g-tick' style='left:{tick:g}%'></i>")


def gauge_row(label, used, expected, *, ahead_hours=None, left_hours=None, position=None, on_schedule=False,
              accent=None, phase=None, forecast=None, early_hours=None, reset=None, weekly_key=None):
    if used is None or expected is None:
        return ""
    caption = f"{used:g}% used, {expected:.0f}% at even pace"
    if on_schedule and phase is None:
        caption += f", on schedule to use its week, {left_hours:.0f} h left"
    elif position is not None and phase not in ("finishing", "used_up"):
        gap = (f"{abs(position):.0f} points ({abs(ahead_hours):.0f} h) {'ahead' if position > 0 else 'behind'}"
               if round(position) else "on pace")
        caption += f", {gap}, {left_hours:.0f} h left"
    elif ahead_hours is not None and left_hours is not None:
        caption += f", {turbo.hours_text(ahead_hours, left_hours)}"
    if phase == "finishing":
        if early_hours is not None:
            caption += f", finishing: on course to run out {early_hours:.1f} h before its reset"
        elif forecast is not None:
            caption += f", finishing: on course for {min(forecast, 100):.0f}% by its reset in {left_hours:.0f} h"
        else:
            caption += f", finishing, {left_hours:.0f} h left"
    elif phase == "used_up":
        caption += f", used up, resets {usage.when(reset)}"
    fill = max(0, min(100, used))
    marks = gauge_marks(used, expected)
    segments = board.weekly_segments(weekly_key, fill, reset) if weekly_key else ""
    if not segments:
        segments = f"<span class='g-used' style='width:{fill:g}%'></span>"
    tint = f" style='--prov:{e(accent)}'" if accent else ""
    return (f"<span class='g-row'{tint}><span>{e(label)}</span><span class='g-bar ubar' aria-hidden='true'>"
            f"{segments}{marks}<i class='u-used' style='left:{fill:g}%'></i></span>"
            f"<span class='g-cap'>{e(caption)}</span></span>")


def notice_state(settings, kind, scope, episode, now):
    muted = silences(settings, kind, now)
    tell = (("never" if muted[""] is None else "tell-all") if "" in muted else
            "tell-project" if scope in muted else "each")
    answered = episode in settings["notice_answers"].get(kind, {}).get(scope, {})
    return tell, tell == "each" and not answered


def tile(kind, root, view, episode, tell, title, facts, choices, usage_anchor):
    action, alerts = ("Change Throttle", "Throttle notifications") if kind == "throttle" else ("This time", "Tell me")
    acts = "".join(f"<button name='choice' value='{e(code)}'{' class=main' if i == 0 else ''}>{e(label)}</button>"
                   for i, (code, label) in enumerate(choices))
    asks = "".join(f"<button name='choice' value='{code}' aria-pressed='{str(tell == code).lower()}'>{e(label)}</button>"
                   for code, label in TELL)
    fields = "".join(f"<input type='hidden' name='{k}' value='{e(v)}'>" for k, v in
                     (("kind", kind), ("project", root), ("view", view), ("episode", episode)))
    return (f"<div class='notice-tile'><h3>{e(title)}</h3><ul>" + "".join(f"<li>{e(fact)}</li>" for fact in facts)
            + f"</ul><a href='/usage#{e(usage_anchor)}'>{e(KINDS[kind])} on Usage →</a>"
              f"<form method='post' action='/work-notice'>{fields}<div class='notice-label'>{action}</div>"
              f"<div class='notice-choices'>{acts}</div><div class='notice-label'>{alerts}</div>"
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
        used += f" {pace['expected']:.0f}% would be even pace now. On day {pace['day']}, Turbo starts at {pace['threshold']} points behind pace and stays on until the week catches up."
    work = ", ".join(f"research on {want[k]}" if k == "research" else turbo.WORDS[k] for k in want)
    episode = turbo_episode(key, pace)
    tell, opened = notice_state(settings, "turbo", str(root), episode, now)
    choices = (("fine", "Fine"), ("off-until", f"Off until the reset ({time.strftime('%a %b %-d', time.localtime(reset))})"),
               ("off-project", "Off for this project"), ("off-program", f"Off for {label} everywhere"))
    choices_tile = tile("turbo", root, view, episode, tell, f"Turbo: {project} is turned up",
                        (used, f"Until its reset on {usage.when(reset)}, this project is turned up for {work}."), choices,
                        f"turbo-{key}")
    return band("turbo", episode=episode, what=f"{what}: this project is turned up", until=e(f"until {turbo.stamp(reset)}"),
                gauge_rows=gauge_row(label, pace.get("used"), pace.get("expected"),
                                     ahead_hours=pace.get("ahead_hours"), left_hours=pace.get("left_hours"),
                                     accent=providers.get(key).accent, weekly_key=key, reset=reset),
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
    if hold and hold.get("checking"):
        return "waiting for the next usage check"
    if hold and (at := hold.get("lift_at")):
        return f"next automatic turn about {usage.when(at)}"
    return ""


def countdown(lift_at, fallback="until the pace allows"):
    return f"<span data-lift-at='{e(lift_at or 0)}'>{e(fallback)}</span>"


def throttle_band(root, view, settings, now, hold, *, foot=False):
    if not hold:
        return ""
    project = board.name_of(root)
    weeks, factor = hold["weeks"], hold["factor"]
    blend, tolerance, hours = hold["blend"], hold["tolerance"], hold["tolerance_hours"]
    if blend is not None and blend > tolerance:
        names = [providers.get(key).label for key, w in weeks.items()
                 if w.get("phase", "pool" if w.get("judged", True) else "settling") == "pool"]
        subject = "Together" if len(names) > 1 else (names[0] if names else "The pool is")
        pool_line = (f"{subject} {blend:.1f} points ahead of pace, past the "
                     f"{tolerance:.1f}-point ({hours:.1f} h) tolerance")
    else:
        pool_line = ". ".join(f"{providers.get(key).label} is on course to run out {w['early_hours']:.1f} h before "
                              f"its reset, past its {pool.tolerance_hours(w['left_hours']):.1f} h tolerance"
                              for key, w in weeks.items() if w.get("early_hours") is not None)
    project_line = f"this project {factor:.1f}×" if factor is not None else "this project waits for weekly room"
    if factor is None:
        project_fact = "A week this project spends on has no room left. It waits while that pace holds."
    elif hold.get("measured"):
        project_fact = ("This wait counts usage by the main agent and its helpers since the automatic turn began. "
                        "Helpers can finish, and their usage can extend the wait.")
    else:
        extra = factor - 1
        wait = f"{extra * 60:.0f} seconds" if extra < 1 else f"{extra:.2g} minutes"
        project_fact = f"At this project’s spend mix ({factor:.1f}×), it waits about {wait} for each minute of work."
    facts = ["Only the next automatic turn waits. Current work can continue. Your messages go through at once.",
             pool_line + ".",
             "The tolerance narrows as the resets approach. It allows one hour of even pace for each day left, plus one hour.",
             project_fact]
    rows = [gauge_row(providers.get(key).label, w["used"], w["expected"],
                      ahead_hours=w["ahead_hours"], left_hours=w["left_hours"],
                      position=w["position"], on_schedule=w["on_schedule"],
                      phase=w.get("phase"), forecast=w.get("forecast"), early_hours=w.get("early_hours"), reset=w["reset"],
                      accent=providers.get(key).accent) for key, w in weeks.items()]
    if not foot and (turn := throttle_turn(hold)):
        facts.append(turn[0].upper() + turn[1:] + ".")
    facts.append("Colony checks usage every minute. The wait can shorten or grow.")
    date = time.strftime("%a %b %-d, %-I:%M %p", time.localtime(hold["reset"]))
    episode = hold["episode"]
    tell, opened = notice_state(settings, "throttle", str(root), episode, now)
    choices_tile = tile("throttle", root, view, episode, tell, f"Throttle · {project} waits between turns", facts,
                        (("run-now", "Skip Throttle here for 6 hours"),
                         ("off-until", f"Disable Throttle for all projects until reset ({date})"),
                         ("off-project", "Disable Throttle for this project"),
                         ("off-all", "Disable Throttle for all projects")), "throttle")
    if view == "inbox":
        return f"<div class='work-notice throttle'>{choices_tile}</div>"
    return band("throttle", episode=episode,
                what=f"{pool_line} · {project_line}",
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
    first = min(holds.values(), key=lambda h: h["lift_at"])
    count = len(holds)
    summary = f"Throttle · {count} project{'s wait' if count != 1 else ' waits'}"
    summary += f" · {throttle_turn(first)}"
    episodes = " ".join(sorted(h["episode"] for h in holds.values()))
    return (f"<details class='card inown' data-k='inbox-throttle' data-episode='{e(episodes)}' open><summary>{e(summary)}</summary>"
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
    elif result == "run-now" and (free := throttle.load().get("run_until", {}).get(str(root), 0)) > now:
        msg = f"The wait is over. Throttle leaves this project alone until {usage.when(free)}."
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

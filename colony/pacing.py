"""The settings and live state behind the Usage page's pacing dials."""
from datetime import datetime
from pathlib import Path

from . import board, maintenance, notices, pool, providers, throttle, turbo, usage
from .board import e


def save_options(form, *, partial=False):
    """Save the pacing fields from either the full Settings form or a single dial."""
    if partial and "lean" in form:
        return pool.set_lean(form["lean"])
    if partial and "reset_choice" in form:
        if form["reset_choice"] not in ("use", "keep") or form.get("program") not in providers.PROVIDERS:
            raise ValueError("Choose a program and whether to use a reset.")
        return pool.choose_reset(form["program"], form["reset_choice"] == "use", form.get("plan_at"))
    with board.board_lock("registry"):
        changes = {key: form[key] for key in ("throttle_enabled", "safe_pause", "safe_pause_session",
                                              "week_pause", "credits", "scratch_clear") if key in form}
        if not partial and not form.get("week_pause", "").strip():
            changes.pop("week_pause", None)
        by_program = {k: form.get(f"turbo_{k}", "off") for k, p in providers.PROVIDERS.items()
                      if (partial and f"turbo_{k}" in form) or (not partial and providers.usable(p))}
        if by_program:
            current = {k: "on" if v else "off" for k, v in board.registry()["settings"]["turbo_by"].items()}
            changes["turbo_by"] = ",".join(f"{k}={v}" for k, v in (current | by_program).items())
        if "throttle_programs" in form:
            changes["throttle_by"] = ",".join(f"{k}={form.get(f'throttle_{k}', 'off')}"
                                              for k, p in providers.PROVIDERS.items() if providers.usable(p))
        for key, value in changes.items():
            try:
                board.set_setting(key, value)
            except KeyError:
                if partial:
                    raise ValueError(f"Enter a valid value for {key.replace('_', ' ')}.") from None
    for key in providers.PROVIDERS:
        if partial and form.get("reset_plan") == key:
            try:
                count = int(form.get("remaining", ""))
                end = datetime.strptime(form.get("expires", ""), "%Y-%m-%dT%H:%M")
                expires = end.timestamp()
                if datetime.fromtimestamp(expires) != end:
                    raise ValueError
            except (ValueError, OverflowError, OSError):
                raise ValueError("Enter the number of resets and a valid local date and time.") from None
            pool.mark_early(key, count=count, expires=expires)
        elif partial and (choice := form.get(f"early_{key}")) in ("on", "off"):
            pool.mark_early(key, on=choice == "on")


def throttle_line(settings, now, holds):
    if not settings["throttle_enabled"]:
        return "Off. Automatic turns start as soon as they can.", False
    if until := throttle.off_until(settings, now):
        return f"Off until {usage.when(until)}.", False
    paced = [p.label for k, p in providers.PROVIDERS.items() if providers.usable(p) and throttle.keeps_pace(k, settings)]
    if not paced:
        return "Off for every program. Automatic turns start as soon as they can.", False
    if not holds:
        only = f" Only {paced[0]}'s week is kept on pace." if len(paced) == 1 else ""
        return "Idle. No projects are waiting between turns." + only, False
    count = len(holds)
    line = f"Holding {count} project{'s' if count != 1 else ''} between turns"
    weeks = max(holds.values(), key=lambda h: h["at"])["weeks"]
    for key, week in weeks.items():
        label = providers.get(key).label
        if (early := week.get("early_hours")) is not None:
            gap = f"{early:.1f}".removesuffix(".0")
            return f"{line}. {label}'s week could run out {gap} {'hour' if gap == '1' else 'hours'} early.", True
    return f"{line} to keep the weeks on pace.", True


def turbo_line(key, settings, now, state):
    if not settings["turbo_by"].get(key, True):
        return "Off for this program.", False
    if until := turbo.off_until(key, settings, now):
        return f"Off until {usage.when(until)}.", False
    if pace := turbo.active_pace(key, state, settings, now):
        if pace.get("hold"):
            return "Holding new Turbo work until reset because the week could run out early.", True
        if pace.get("early"):
            return "Active now for an early reset.", True
        if pace.get("stretch"):
            return "Active now to use spare capacity before reset.", True
        return "Active now because the week is behind pace.", True
    rec = state.get(key) or {}
    if not rec:
        return "Idle. Waiting for the first pacing check.", False
    if rec.get("on") or rec.get("down") or rec.get("disabled") or now - rec.get("at", 0) > turbo.FRESH:
        return "Idle. Waiting for a new pacing check.", False
    why = rec.get("why")
    return (f"Idle ({why})." if why else "Idle. No extra work is being started."), False


def current_windows(held, now):
    windows = held.get("windows") or {held.get("window"): {"resets_at": held.get("resets_at")}}
    return {key: v for key, v in windows.items() if key and (v.get("resets_at") or float("inf")) > now}


def safe_pause_line(settings, now, pauses):
    waiting = 0
    for root, held in pauses.items():
        threshold = usage.threshold(Path(root))
        if threshold and any(
            not v.get("program") and (not held.get("credits")
                                      or (v.get("used") or 0) >= usage.limit(window, threshold))
            for window, v in current_windows(held, now).items()
        ):
            waiting += 1
    if waiting:
        return f"Pausing {waiting} project{'s' if waiting != 1 else ''} at a usage threshold.", True
    if not settings["safe_pause"]:
        return "Off for projects that follow the board setting.", False
    return "Idle. No projects are paused at a safe-pause threshold.", False


def week_limit_line(settings, now, programs, pauses):
    try:
        shares = board.week_shares(settings["week_pause"])
    except ValueError:
        shares = {}
    limits = {key: pct for key in programs if (pct := shares.get(key, shares.get("*")))
              and not (pct >= 100 and usage.uses_credits(key))}
    past = usage.weeks_past(limits, now)
    if past:
        names = ", ".join(providers.get(v["program"]).label for v in past.values())
        return f"Blocking new work at the week limit on {names}.", True
    held = sum(any(v.get("program") for v in current_windows(p, now).values()) for p in pauses.values())
    if held:
        return f"Pausing {held} project{'s' if held != 1 else ''} at a week limit.", True
    if limits:
        return "Idle. No program has reached its week limit.", False
    return "Off for projects that follow the board setting.", False


def credits_line(mode, now, programs, marks):
    allowed, stopped = [], []
    for key, prov in programs.items():
        reading = usage.reading(key) or {}
        if not reading.get("credits"):
            continue
        uses = mode == "use" or bool((marks.get(key) or {}).get("full"))
        point = 100 if uses else usage.CREDIT_STOP
        if any((v.get("used") or 0) >= point for v in current_windows(reading, now).values()):
            (allowed if uses else stopped).append(prov.label)
    if stopped or allowed:
        lines = []
        if stopped:
            lines.append(f"Stopping {', '.join(stopped)} short of spending credits.")
        if allowed:
            lines.append(f"Allowing credits past the limit on {', '.join(allowed)}.")
        return " ".join(lines), True
    if mode == "use":
        return "Ready to allow credits when a program reaches its limit.", False
    return "Idle. No program is being held back from spending credits.", False


def early_line(programs, marks):
    if not programs:
        return "No programs are available to mark for an early reset.", False
    marked = [p.label + (" (to 100%, credits allowed)" if marks[key].get("full") else "")
              for key, p in programs.items() if marks.get(key) and marks[key].get("use", True)]
    if marked:
        return f"Prioritizing {' and '.join(marked)} for your reset.", True
    if any(marks.values()):
        return "Keeping your resets this week.", False
    return "No weeks are marked for an early reset.", False


def scratch_line(days, running, state):
    if running and days:
        return "The daily scratch check is running.", True
    if not days:
        count = (state.get("due") or {}).get("count", 0)
        checked = state.get("at") and not state.get("removal") and not running
        last = f" The last check found {count} eligible." if checked else ""
        return "Counting eligible entries without clearing them." + last, False
    if state.get("at") and state.get("removal"):
        count = (state.get("freed") or {}).get("count", 0)
        line = f"The last check cleared {count} scratch {'entry' if count == 1 else 'entries'}."
        if days != state["removal"]:
            line += f" The new {days * 24}-hour rule starts at the next check."
        return line, False
    return "Waiting for the next daily check to clear eligible scratch.", False


def option_form(back, fields):
    return (f"<form method='post' action='/options'><input type='hidden' name='pacing_only' value='1'>"
            f"<input type='hidden' name='back' value='{e(back)}'>{fields}</form>")


def switch(field, on, label, back, *, resume="", program="", caption=""):
    button = (f"<button class='pace-switch' type='submit' role='switch' aria-checked='{str(on).lower()}' "
              f"aria-label='{e(label)}' name='{e(field)}' value='{'off' if on else 'on'}'>"
              f"{'On' if on else 'Off'}<span aria-hidden='true'></span></button>")
    if caption:
        button = f"<span>{e(caption)}</span>" + button
    if resume:
        return (f"<form method='post' action='{resume}'><input type='hidden' name='back' value='{e(back)}'>"
                f"<input type='hidden' name='program' value='{e(program)}'>{button}</form>")
    return option_form(back, button)


def reset_choice(key, mark):
    keep = mark.get("use", True)
    return (f"<input type='hidden' name='program' value='{e(key)}'>"
            f"<input type='hidden' name='plan_at' value='{mark['at']}'>"
            f"<button class='quiet' name='reset_choice' value='{'keep' if keep else 'use'}' formaction='/options'>"
            f"{'Keep it' if keep else 'Use one this week'}</button>")


def early_switches(programs, marks, back, now, state):
    rows = []
    for key, prov in programs.items():
        mark = marks.get(key) or {}
        deadline = mark.get("expires")
        expires = datetime.fromtimestamp(deadline).strftime("%Y-%m-%dT%H:%M") if deadline else ""
        zone = datetime.fromtimestamp(deadline or now).astimezone().tzname()
        rule = ("Each refill starts a new week." if prov.reset_restarts_week
                else "Refills keep the scheduled renewal date.")
        toggle = switch(f"early_{key}", bool(mark), f"Use {prov.label}'s week early", back, caption=prov.label)
        plan = ""
        if deadline:
            toggle = option_form(back, f"<span>{e(prov.label)}</span>" + reset_choice(key, mark))
            plan = f"<strong>{mark['remaining']} left until {e(usage.when(deadline))} {e(zone)}</strong>"
            used, _ = pool.week(key)
            pace = pool.reset_pace(key, mark, now, used) if used is not None else None
            if not mark.get("use", True):
                plan += f"<p>{e(mark.get('why', ''))}</p>"
            elif not pace:
                plan += "<p>Waiting for this week's reading.</p>"
            elif used >= 100:
                plan += "<p>Use a reset with your provider now. Colony will detect the refill.</p>"
            else:
                total = f", {pace['points'] + 100:g} including the last refill by renewal" if pace["finish"] else ""
                goal = "one reset this week" if "use" in mark else "all resets"
                plan += f"<p>{pace['points']:g} points to use {goal}{total}.</p>"
                rec = state.get(key) or {}
                recent = rec.get("recent_rate")
                if recent is not None and rec.get("early") and now - rec.get("at", 0) <= turbo.FRESH:
                    plan += f"<p>Recent estimate {recent:.2f} points/hour."
                    if deadline <= mark["resets_at"]:
                        minimum = pace["points"] * 3600 / (deadline - now)
                        plan += f" Need {minimum:.2f} to use {goal}."
                    plan += "</p>"
                plan += f"<p>Target {pace['hourly']:.2f} points/hour. Next 100% by {e(usage.when(pace['next_at']))}.</p>"
        fields = (f"<input type='hidden' name='reset_plan' value='{e(key)}'>"
                  f"<label>Resets left<input name='remaining' type='number' min='1' max='999' "
                  f"value='{mark.get('remaining', 1)}' required></label>"
                  f"<label>Expires ({e(zone)})<input type='datetime-local' name='expires' value='{expires}' required></label>"
                  "<button class='quiet'>Save resets</button>")
        remove = option_form(back, f"<button class='quiet' name='early_{e(key)}' value='off'>Remove plan</button>") if deadline else ""
        rows.append(f"<div class='reset-plan'>{toggle}{plan}<details>"
                    f"<summary>{'Edit plan' if deadline else 'Set number and expiry'}</summary>"
                    f"<p>{rule} Redeem each reset with {e(prov.label)} when Colony alerts you.</p>"
                    f"{option_form(back, fields)}{remove}</details></div>")
    return "".join(rows)


def lean_control(now):
    """Where new helpers go, first on Usage: a program, or Auto between them."""
    programs = {k: p for k, p in providers.PROVIDERS.items() if providers.usable(p)}
    if len(programs) < 2:
        return ""
    mark = pool.lean(now)
    selected = mark["program"] if mark else "auto"
    choices = [(k, p.label) for k, p in programs.items()]
    choices.insert(1, ("auto", "Auto"))
    buttons = "".join(f"<button name='lean' value='{e(key)}' aria-pressed='{str(selected == key).lower()}'>"
                      f"{e(label)}</button>" for key, label in choices)
    if mark:
        label = providers.get(selected).label
        until = datetime.fromtimestamp(mark["resets_at"]).strftime("%a %-I:%M %p")
        line = f"New helpers go to {label} until {until}."
        if selected not in programs or now - ((usage.reading(selected) or {}).get("at") or 0) > turbo.STALE:
            line = f"Waiting for a current reading from {label} until {until}."
        elif pool.kept(selected, now) or usage.builds_stop(selected, now):
            line = f"{label} has no room right now. Auto fills in until {until}."
    else:
        line = pool.board_line(now) or "Auto balances new helpers across available programs."
    return ("<div class='card lean-card' id='lean'><h3>New helpers</h3>"
            + option_form("/usage#lean", f"<div class='lean-picker' role='group' aria-label='New helpers'>{buttons}</div>")
            + f"<p>{e(line)}</p></div>")


def reset_controls(now):
    """The resets held, under the weeks they would refill."""
    programs = {k: p for k, p in providers.PROVIDERS.items() if providers.usable(p)}
    if not programs:
        return ""
    marks = {k: pool.reset_plan(k, now) for k in programs}
    status, active = early_line(programs, marks)
    return ("<div class='reset-controls'>"
            f"<div id='early-reset' class='{'pace-acting' if active else ''}'><h3>Manual resets</h3>"
            f"<p>{e(status)}</p><div class='pace-control'>"
            + early_switches(programs, marks, "/usage#early-reset", now, turbo.load()) + "</div></div></div>")


def value_form(anchor, fields):
    return option_form(f"/usage#{anchor}", fields + "<button class='quiet'>Save</button>")


def field(name, value, label, *, unit="", visible=False, size=4):
    caption = e(label) + " " if visible else ""
    return (f"<label>{caption}<input name='{name}' value='{e(value or 'off')}' "
            f"aria-label='{e(label)}' size='{size}' required>{e(unit)}</label>")


def row(anchor, title, status, default, control, *, values=False):
    line, acting = status
    css = "pace-row" + (" pace-acting" if acting else "") + (" pace-values" if values else "")
    return (f"<div class='{css}' id='{anchor}'><h3>{e(title)}</h3>"
            f"<div class='pace-description'><p>{e(line)}</p><p class='muted'>{e(default)}</p></div>"
            f"<div class='pace-control'>{control}</div></div>")


def safe_pause_help(settings):
    overall, cap = settings["safe_pause"], settings["safe_pause_session"]
    if not overall:
        return ("Overall is off, so neither window triggers Safe pause. Week limits and credit stops still apply. "
                f"Set Overall to {board.DEFAULT_SETTINGS['safe_pause']}% to restore the default.")
    session = min(overall, cap) if cap else overall
    return (f"When a program uses {session}% of its 5-hour allowance or {overall}% of its week, "
            "its projects save progress and pause new work. They resume automatically after the limits reset or usage drops enough. "
            "The 5-hour window uses the lower of the two settings.")


def html(settings, roots, now):
    programs = {k: p for k, p in providers.PROVIDERS.items() if providers.usable(p)}
    state = turbo.load()
    pauses = {root: p for root, p in usage.paused().items() if Path(root) in roots}
    marks = {key: pool.early_mark(key, now, expire=False) for key in programs}
    mode = settings["credits"]
    days = maintenance.allowed()
    throttle_resume = throttle.off_until(settings, now) and settings["throttle_enabled"]
    rows = [row("throttle", "Throttle", throttle_line(settings, now, notices.active_holds(roots, settings, now)),
                "On by default. If usage is running ahead, projects wait between automatic turns. "
                "The wait counts helper usage too. Your messages still go through.",
                switch("throttle_enabled", throttle.enabled(settings, now), "Throttle", "/usage#throttle",
                       resume="/throttle/resume" if throttle_resume else ""))]
    for key, prov in programs.items():
        anchor = f"turbo-{key}"
        resume = turbo.off_until(key, settings, now) and settings["turbo_by"].get(key, True)
        rows.append(row(anchor, f"Auto Turbo · {prov.label}", turbo_line(key, settings, now, state),
                        "On by default. Allows Colony to start more approved work when the week has room.",
                        switch(f"turbo_{key}", not turbo.switched_off(key, settings, now), f"Automatic Turbo for {prov.label}",
                               f"/usage#{anchor}", resume="/turbo/resume" if resume else "", program=key)))
    rows.append(row("safe-pause", "Safe pause", safe_pause_line(settings, now, pauses),
                    safe_pause_help(settings),
                    value_form("safe-pause", field("safe_pause", settings["safe_pause"], "Overall", unit="%", visible=True)
                               + field("safe_pause_session", settings["safe_pause_session"], "5-hour", unit="%", visible=True)),
                    values=True))
    rows.append(row("week-limit", "Week limit", week_limit_line(settings, now, programs, pauses),
                    "Off by default. Set 80% to stop new work on a program once it has used four fifths of its week.",
                    value_form("week-limit", field("week_pause", board._week_text(settings["week_pause"]),
                                                  "Week limit (%, or program=%)", size=18)), values=True))
    options = "".join(f"<option value='{key}'{' selected' if key == mode else ''}>{label}</option>"
                      for key, label in (("stop", "Stop"), ("use", "Use")))
    rows.append(row("credits", "Credits past a limit", credits_line(mode, now, programs, marks),
                    "Stop (default) pauses before spending credits. Chat queues messages during a credit stop. Use allows paid work past the limit.",
                    value_form("credits", f"<select name='credits' aria-label='Credits past a limit'>{options}</select>"),
                    values=True))
    rows.append(row("scratch-clearing", "Scratch clearing", scratch_line(days, maintenance.running(), maintenance.state()),
                    f"Cleanup runs daily at {maintenance.HOUR[0]}:{maintenance.HOUR[1]:02d} a.m. on this computer. "
                    "Set how many days temporary files can sit untouched. Off counts them without deleting them.",
                    value_form("scratch-clearing", field("scratch_clear", days, "Scratch age in days", unit=" day" if days == 1 else " days")),
                    values=True))
    return "<h2>Pacing dials</h2><div class='card pacing-card'>" + "".join(rows) + "</div>"

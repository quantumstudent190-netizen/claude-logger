"""Timers: a message delivered to Claude at a time (PC clock, local time). Kept in the logger's state (kind "timer"),
so every session and both accounts see them.

  when    "09:00", "7PM", "7:30pm", "2026-12-24 08:00"  -> a clock time (today, or tomorrow if already past)
          "35m", "35 minutes", "2h", "1h30m", "90s"      -> a countdown from now
  repeat  ""            once, then gone
          "yes"         clock time: daily at that time; countdown: a new countdown of the same length each time
          "daily" "weekly" "monthly" "yearly" "weekdays" "weekends"
          "mon,wed,fri" (any day names), "every 2h", "every 3 days", "every 45m", "every 2 weeks"
Delivery: `logger.py timer-watch` (a Claude Monitor) waits for the next due timer of this session (or of none),
prints its message and ends, which wakes Claude; the prompt hook also lists due and next timers."""
import calendar, json, re, time, uuid
from datetime import datetime, timedelta

KIND = "timer"
UNITS = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hr": 3600, "hour": 3600,
         "d": 86400, "day": 86400, "w": 604800, "week": 604800}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _span(text):
    """'1h30m' / '35 minutes' / '90s' -> seconds, or None"""
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+)", text.lower())
    if not parts or re.sub(r"[\d.\s]|[a-z]+", "", text.lower()):
        return None
    total = 0.0
    for n, u in parts:
        u = u.rstrip("s") if u not in ("s",) and u.rstrip("s") in UNITS else u
        if u not in UNITS:
            return None
        total += float(n) * UNITS[u]
    return total or None


def _clock(text, now):
    """'09:00' / '7PM' / '7:30 pm' / '2026-12-24 08:00' -> the next such moment (local PC time), or None"""
    t = text.strip().lower()
    try:
        return datetime.fromisoformat(t)
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
    if not m or (m.group(2) is None and m.group(3) is None):
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if not 1 <= h <= 12: raise ValueError(f"bad hour in {text!r}")
        h = h % 12 + (12 if ap == "pm" else 0)
    if h > 23 or mi > 59: raise ValueError(f"bad time {text!r}")
    at = now.replace(hour=h, minute=mi, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def _add_months(at, n):
    y, m = divmod(at.month - 1 + n, 12)
    y, m = at.year + y, m + 1
    return at.replace(year=y, month=m, day=min(at.day, calendar.monthrange(y, m)[1]))


def _next(t, after):
    """the next firing after `after` for a repeating timer t, or None (once)"""
    r, at = t["repeat"], datetime.fromisoformat(t["at"])
    if not r:
        return None
    if r == "yes":
        r = f"every {t['span']}s" if t.get("span") else "daily"
    while at <= after:
        if r == "daily": at += timedelta(days=1)
        elif r == "weekly": at += timedelta(weeks=1)
        elif r == "monthly": at = _add_months(datetime.fromisoformat(t["first"]), t.setdefault("n", 0) + 1); t["n"] += 1
        elif r == "yearly": at = _add_months(datetime.fromisoformat(t["first"]), 12 * (t.setdefault("n", 0) + 1)); t["n"] += 1
        elif r in ("weekdays", "weekends") or re.fullmatch(r"[a-z]{3}(,[a-z]{3})*", r):
            want = {0, 1, 2, 3, 4} if r == "weekdays" else {5, 6} if r == "weekends" else {DAYS.index(d) for d in r.split(",")}
            at += timedelta(days=1)
            while at.weekday() not in want: at += timedelta(days=1)
        elif r.startswith("every "):
            at += timedelta(seconds=_span(r[6:]))
        else:
            raise ValueError(f"unknown repeat {r!r}")
    return at


def _check_repeat(r):
    if r in ("", "yes", "daily", "weekly", "monthly", "yearly", "weekdays", "weekends"): return
    if re.fullmatch(r"[a-z]{3}(,[a-z]{3})*", r) and all(d in DAYS for d in r.split(",")): return
    if r.startswith("every ") and _span(r[6:]): return
    raise ValueError(f"repeat must be one of: '' yes daily weekly monthly yearly weekdays weekends, day names like "
                     f"'mon,fri', or 'every 2h' / 'every 3 days' (got {r!r})")


def set_timer(when, message, repeat="", session=None):
    """set a timer: `when` is a PC-clock time ("09:00", "7PM") or a countdown ("35m", "1h30m"); `message` is what
    Claude receives then; `repeat` "" = once, "yes" = daily (clock) or same countdown again, or daily/weekly/monthly/
    yearly/weekdays/weekends/"mon,fri"/"every 2h"/"every 3 days". Returns its id and first firing (local time)"""
    import logger
    now = datetime.now()
    repeat = (repeat or "").strip().lower()
    _check_repeat(repeat)
    span = _span(when)
    at = now + timedelta(seconds=span) if span else _clock(when, now)
    if at is None:
        raise ValueError(f"cannot read the time {when!r}: use 09:00, 7PM, 7:30pm, 2026-12-24 08:00, 35m, 1h30m")
    if repeat and at <= now:
        raise ValueError("a repeating timer needs a first time in the future")
    tid = uuid.uuid4().hex[:6]
    t = {"id": tid, "when": when, "at": at.isoformat(timespec="seconds"), "first": at.isoformat(timespec="seconds"),
         "repeat": repeat, "span": span, "message": message, "session": logger.who(session), "made": now.isoformat(timespec="seconds")}
    logger.state_set(KIND, tid, json.dumps(t), session)
    return {"timer": tid, "fires": t["at"], "repeat": repeat or "once", "message": message}


def all_timers():
    import logger
    rows = logger.db().execute("SELECT key, value FROM state WHERE kind=?", (KIND,)).fetchall()
    return sorted((json.loads(v) for _, v in rows), key=lambda t: t["at"])


def list_timers():
    """every timer: id, next firing (local PC time), repeat, message, the session it belongs to"""
    return [{k: t[k] for k in ("id", "at", "repeat", "message", "session")} for t in all_timers()]


def del_timer(timer):
    """remove a timer by id"""
    import logger
    return logger.state_del(KIND, timer)


def due(session=None, take=True):
    """timers whose time has come (this session's and unowned ones when session is given). With take, each fired
    one is moved to its next time, or removed if it fires once"""
    import logger
    now, out = datetime.now(), []
    for t in all_timers():
        if datetime.fromisoformat(t["at"]) > now or (session and t["session"] not in (session, None, "", "?")):
            continue
        out.append({"id": t["id"], "due": t["at"], "message": t["message"], "repeat": t["repeat"] or "once"})
        if take:
            nxt = _next(t, now)
            if nxt is None:
                logger.state_del(KIND, t["id"])
            else:
                t["at"] = nxt.isoformat(timespec="seconds")
                logger.state_set(KIND, t["id"], json.dumps(t))
    return out


def watch(session=None, poll=10.0):
    """wait until a timer of this session (or of none) is due, print it and return (a Monitor wakes Claude then)"""
    while True:
        d = due(session)
        if d:
            for x in d:
                print(f"TIMER {x['id']} ({x['repeat']}, due {x['due']}): {x['message']}", flush=True)
            return d
        time.sleep(poll)

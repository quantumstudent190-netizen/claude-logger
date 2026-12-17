"""UserPromptSubmit hook: with every prompt of the owner, a short reminder to keep the supreme memory (logger state)
current, and what it holds now (live schedules, jobs, accounts), so both Claude accounts work from the same list."""
import json, os, sys, time
sys.path.insert(0, str(__import__("pathlib").Path.home() / ".claude" / "logger"))
try:   # every request goes on the to-do list; keep_going checks that one was written since
    _ev = json.load(sys.stdin)
    _sid = str(_ev.get("session_id", ""))[:12]
    if _sid:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), f"prompt-{_sid}"), "w") as _f: _f.write(str(time.time()))
    print("TO-DO CHECK: put every goal or task in this message on the logger list now (logger.py goal ... / state todo 'goal N/what' 'step'); "
          "if it adds nothing new, log that with logger.py write.")
except Exception:
    pass
try:
    import logger
    rows = logger.state_get()
    kinds = {}
    for r in rows: kinds.setdefault(r["kind"], []).append(r["key"])
    held = "; ".join(f"{k} ({len(v)}): {', '.join(v[:8])}" for k, v in sorted(kinds.items())) or "empty"
    print("MEMORY CHECK (owner's standing order): before answering, update what changed: project memory files + MEMORY.md, "
          "logger goal/log/heartbeat, and the SUPREME MEMORY (logger state_set/state_del): schedules local "
          "(list_scheduled_tasks) and cloud (RemoteTrigger list), jobs (jobs.py ls), accounts, repos, standing facts. "
          f"Supreme memory holds: {held}.")
    now = logger.account()   # owner's order 2026-12-16: the account in use, by his name for it, with every prompt
    mark = os.path.join(os.path.dirname(os.path.abspath(__file__)), "last-account")
    before = open(mark, encoding="utf-8").read().strip() if os.path.exists(mark) else now
    print(f"ACCOUNT NOW: {logger.account_name(now)} ({now or '?'}).")
    if now and before != now:
        print(f"ACCOUNT CHANGED: {logger.account_name(before)} -> {logger.account_name(now)}. Run the /switch skill now "
              "(Skill tool, skill 'switch'), before anything else; messages from before the switch may be hidden.")
        logger.log_write(f"account changed: {logger.account_name(before)} -> {logger.account_name(now)}", tags="account")
    if now:
        with open(mark, "w", encoding="utf-8") as f: f.write(now)

except Exception as e:
    print(f"MEMORY CHECK: update memory, schedules and logger state (logger unreadable: {type(e).__name__})")


try:   # an owner prompt on this account: it works again, so its usage-limit mark is cleared (logger/accounts.py)
    import os as _o, sys as _s
    _s.path.insert(0, _o.path.join(_o.path.expanduser("~"), ".claude", "logger")); import accounts as _a; _a.working()
except Exception:
    pass

try:   # timers (logger timers.py): due ones and the next few, so Claude sees them with every owner prompt
    import timers as _tm
    from datetime import datetime as _dt
    _all = _tm.all_timers()
    if _all:
        _now = _dt.now()
        print("TIMERS (PC clock " + _now.strftime("%H:%M") + "): " + "; ".join(
            f"{'DUE ' if _dt.fromisoformat(t['at']) <= _now else ''}{t['id']} {t['at'][5:16].replace('T', ' ')} ({t['repeat'] or 'once'}): {t['message'][:120]}" for t in _all[:6]))
except Exception as e:
    print(f"TIMERS unreadable: {type(e).__name__}")

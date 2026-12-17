"""Logger: a shared notebook for every Claude session on this PC.

One SQLite file (~/.claude/logger/logger.db) holds three things:
  logs      - notes anyone writes (title + body), found by date span -> day -> titles -> read
  sessions  - who is alive and where they work (heartbeats), so sessions never clash
  tasks     - started/ended tasks, for time context (what ran, when, for how long)
  state     - the supreme memory: containers of live things (kind -> key -> value), e.g. schedules, accounts,
              jobs, repos, facts; shared by every session and both Claude accounts on this PC, so they stay in sync
  calls     - every tool call any session makes (tool, short summary), written by the PostToolUse hook

Same code, two doors:
  MCP server:   python logger.py serve          (registered as the "logger" MCP server)
  Command line: python logger.py <command> ...  (python logger.py -h lists them)
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

DB = Path(os.environ.get("LOGGER_DB") or Path.home() / ".claude" / "logger" / "logger.db")
ALIVE_MIN = 15  # a session that has not checked in for this many minutes is "recent", not "alive"


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY, at REAL, session TEXT, project TEXT, title TEXT, body TEXT, tags TEXT);
        CREATE TABLE IF NOT EXISTS sessions (session TEXT PRIMARY KEY, first REAL, last REAL, project TEXT, cwd TEXT, doing TEXT, files TEXT);
        CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, session TEXT, project TEXT, title TEXT, started REAL, ended REAL, outcome TEXT);
        CREATE TABLE IF NOT EXISTS goals (id INTEGER PRIMARY KEY, at REAL, session TEXT, project TEXT, words TEXT, meaning TEXT, done REAL);
        CREATE TABLE IF NOT EXISTS state (kind TEXT, key TEXT, value TEXT, at REAL, session TEXT, account TEXT, PRIMARY KEY (kind, key));
        CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, at REAL, session TEXT, account TEXT, project TEXT, tool TEXT, summary TEXT, ok INTEGER);
        CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
        CREATE INDEX IF NOT EXISTS logs_at ON logs(at);
        CREATE INDEX IF NOT EXISTS tasks_started ON tasks(started);""")
    return c


def iso(t):
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else None


def dur(s):
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def day_range(start, end=None):
    """'2026-12-09' or '2026-12-01..2026-12-09' or (start, end) -> unix span covering whole days"""
    if end is None and start and ".." in start:
        start, end = start.split("..", 1)
    a = datetime.strptime(start, "%Y-%m-%d") if start else datetime(2000, 1, 1)
    b = datetime.strptime(end or start, "%Y-%m-%d") if (end or start) else datetime(2100, 1, 1)
    return a.timestamp(), (b + timedelta(days=1)).timestamp()


def who(session):
    return session or os.environ.get("CLAUDE_SESSION_ID") or os.environ.get("LOGGER_SESSION") or f"pid-{os.getppid()}"


# ---------------------------------------------------------------- operations (shared by MCP and CLI)

def log_write(title, body="", session=None, project=None, tags=""):
    with db() as c:
        i = c.execute("INSERT INTO logs (at, session, project, title, body, tags) VALUES (?,?,?,?,?,?)",
                      (time.time(), who(session), project or os.getcwd(), title, body, tags)).lastrowid
    return {"id": i, "at": iso(time.time())}


def log_span(query="", project=""):
    """first and last log dates, and how many logs each day has"""
    with db() as c:
        rows = c.execute("SELECT date(at,'unixepoch','localtime') d, COUNT(*) n FROM logs WHERE (title LIKE ? OR body LIKE ? OR tags LIKE ?)"
                         " AND project LIKE ? GROUP BY d ORDER BY d", (f"%{query}%",) * 3 + (f"%{project}%",)).fetchall()
    return {"first": rows[0]["d"] if rows else None, "last": rows[-1]["d"] if rows else None,
            "days": {r["d"]: r["n"] for r in rows}}


def log_list(days, query="", project="", limit=200):
    """titles in a day ('2026-12-09') or day zone ('2026-12-01..2026-12-09'), newest first"""
    a, b = day_range(days)
    with db() as c:
        rows = c.execute("SELECT id, at, session, project, title, tags FROM logs WHERE at>=? AND at<? AND (title LIKE ? OR body LIKE ? OR tags LIKE ?)"
                         " AND project LIKE ? ORDER BY at DESC LIMIT ?", (a, b, *(f"%{query}%",) * 3, f"%{project}%", limit)).fetchall()
    return [{"id": r["id"], "at": iso(r["at"]), "title": r["title"], "session": r["session"], "project": r["project"], "tags": r["tags"]} for r in rows]


def log_read(ids):
    ids = [int(i) for i in (ids if isinstance(ids, list) else str(ids).replace(",", " ").split())]
    with db() as c:
        rows = c.execute(f"SELECT * FROM logs WHERE id IN ({','.join('?' * len(ids))}) ORDER BY at", ids).fetchall()
    return [dict(r) | {"at": iso(r["at"])} for r in rows]


def heartbeat(doing, project=None, files="", session=None):
    """say you are alive, where, and on what (call at each task switch; other sessions read it to avoid clashes)"""
    s, now = who(session), time.time()
    with db() as c:
        c.execute("INSERT INTO sessions (session, first, last, project, cwd, doing, files) VALUES (?,?,?,?,?,?,?) "
                  "ON CONFLICT(session) DO UPDATE SET last=excluded.last, project=excluded.project, cwd=excluded.cwd, "
                  "doing=excluded.doing, files=excluded.files", (s, now, now, project or os.getcwd(), os.getcwd(), doing, files))
    return {"session": s, "at": iso(now)}


def sessions(hours=24):
    """sessions seen in the last `hours`: alive (checked in within 15 min) or recent, with where they work"""
    now = time.time()
    with db() as c:
        rows = c.execute("SELECT * FROM sessions WHERE last>=? ORDER BY last DESC", (now - hours * 3600,)).fetchall()
    return [{"session": r["session"], "state": "alive" if now - r["last"] < ALIVE_MIN * 60 else "recent",
             "last_seen": iso(r["last"]), "since": iso(r["first"]), "project": r["project"], "doing": r["doing"], "files": r["files"]}
            for r in rows]


def task_start(title, project=None, session=None):
    with db() as c:
        i = c.execute("INSERT INTO tasks (session, project, title, started) VALUES (?,?,?,?)",
                      (who(session), project or os.getcwd(), title, time.time())).lastrowid
    heartbeat(title, project, session=session)
    return {"task": i, "started": iso(time.time())}


def task_end(task=None, outcome="done", session=None):
    """end a task (default: this session's newest open one)"""
    with db() as c:
        if task is None:
            r = c.execute("SELECT id FROM tasks WHERE session=? AND ended IS NULL ORDER BY started DESC LIMIT 1", (who(session),)).fetchone()
            if not r:
                return {"error": "no open task for this session"}
            task = r["id"]
        c.execute("UPDATE tasks SET ended=?, outcome=? WHERE id=?", (time.time(), outcome, int(task)))
    return {"task": int(task), "ended": iso(time.time())}


def time_context(n=10, session=None, everyone=False):
    """now, plus your n most recent tasks: started, ended, how long (open ones: running for how long)"""
    now = time.time()
    with db() as c:
        q = "SELECT * FROM tasks " + ("" if everyone else "WHERE session=? ") + "ORDER BY started DESC LIMIT ?"
        rows = c.execute(q, ((int(n),) if everyone else (who(session), int(n)))).fetchall()
    return {"now": iso(now), "tasks": [{"task": r["id"], "title": r["title"], "session": r["session"], "started": iso(r["started"]),
                                         "ended": iso(r["ended"]), "took": dur((r["ended"] or now) - r["started"]) + ("" if r["ended"] else " (running)"),
                                         "outcome": r["outcome"]} for r in rows]}


def goal_set(words, meaning, project=None, session=None):
    """save the user's goal in their OWN words, plus your meaning of it (what done looks like), so vague words keep the sense first given"""
    with db() as c:
        i = c.execute("INSERT INTO goals (at, session, project, words, meaning) VALUES (?,?,?,?,?)",
                      (time.time(), who(session), project or os.getcwd(), words, meaning)).lastrowid
    return {"goal": i, "at": iso(time.time())}


def goal_get(project="", session=None, everyone=False, n=5):
    """the user's open goals (their words + the saved meaning), newest first: read when you cannot recall the goal word for word"""
    with db() as c:
        q = "SELECT * FROM goals WHERE done IS NULL AND project LIKE ?" + ("" if everyone else " AND session=?") + " ORDER BY at DESC LIMIT ?"
        rows = c.execute(q, (f"%{project}%", *(() if everyone else (who(session),)), int(n))).fetchall()
    return [{"goal": r["id"], "at": iso(r["at"]), "session": r["session"], "project": r["project"], "words": r["words"], "meaning": r["meaning"]} for r in rows]


def goal_done(goal):
    """mark a goal finished (only when the user's goal is completely done)"""
    with db() as c:
        c.execute("UPDATE goals SET done=? WHERE id=?", (time.time(), int(goal)))
    return {"goal": int(goal), "done": iso(time.time())}


def account():
    """which Claude account this session runs on (its e-mail): the app sets CLAUDE_CODE_USER_EMAIL for each session;
    ~/.claude.json (the terminal's last sign-in) only when that is missing, since it goes stale when the app switches"""
    if os.environ.get("CLAUDE_CODE_USER_EMAIL"): return os.environ["CLAUDE_CODE_USER_EMAIL"]
    try: return (json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8")).get("oauthAccount") or {}).get("emailAddress", "")
    except Exception: return ""


def account_name(email=None):
    """the owner's name for an account (logger state kind=accountname, key=e-mail), else the e-mail itself"""
    email = email if email is not None else account()
    try: return (state_get("accountname", email) or [{}])[0].get("value") or email or "?"
    except Exception: return email or "?"


def state_set(kind, key, value, session=None):
    """save one live thing in the supreme memory: kind is the container (schedule, account, job, repo, fact, ...),
    key its name, value any text or JSON (e.g. a schedule's id, cron, where it runs, enabled, last run). Replaces the old value"""
    c = db()
    c.execute("INSERT OR REPLACE INTO state VALUES (?,?,?,?,?,?)", (kind, key, value, time.time(), who(session), account()))
    c.commit()
    return {"saved": f"{kind}/{key}"}


def state_get(kind="", key="", query=""):
    """read the supreme memory: everything, one container (kind), one thing (kind + key), or what contains query"""
    q, a = "SELECT * FROM state WHERE 1=1", []
    if kind: q += " AND kind=?"; a.append(kind)
    if key: q += " AND key=?"; a.append(key)
    if query: q += " AND (key LIKE ? OR value LIKE ?)"; a += [f"%{query}%"] * 2
    return [dict(r, at=iso(r["at"])) for r in db().execute(q + " ORDER BY kind, key", a)]


def state_del(kind, key):
    """remove one thing that is no longer live (a deleted schedule, a finished job)"""
    c = db(); n = c.execute("DELETE FROM state WHERE kind=? AND key=?", (kind, key)).rowcount; c.commit()
    return {"removed": n}


# Enforced context: kind=context entries are printed with EVERY owner prompt (hooks/prompt_memory.py) so each
# session always holds them. Defaults ship ready-made; a value "file:PATH#SECTION" is read live from that file.
DEFAULT_CONTEXT = {
    "mid-task": "file:~/.claude/hooks/directives.md#MID",
    "startup-skills": "New codebase project or big task, BEFORE any plan or code: 1 /laziness (reuse what exists), "
        "2 /ponytail (smallest code), 3 /generalize (reach every case), 4 /robustness (never a quiet wrong answer), "
        "5 Spec Kit if the goal is vague: `specify init . --ai claude` then /speckit.specify -> /speckit.clarify -> "
        "/speckit.plan -> /speckit.tasks -> /speckit.implement. Finishing code: /untangle-codebase, /ponytail, "
        "/ponytail-review, /ponytail-audit, /generalize, /ship-everywhere.",
    "context-mode": "Big outputs (logs, test runs, web pages, JSON): run them through the context-mode plugin tools "
        "(ctx_execute / ctx_fetch_and_index / ctx_search) so only the answer enters context. Check: /context-mode:ctx-doctor.",
}


def context(seed=True):
    """the enforced context every session must hold: kind=context entries (defaults seeded if missing), file: values read live"""
    if seed:
        have = {r["key"] for r in state_get("context")}
        for k, v in DEFAULT_CONTEXT.items():
            if k not in have: state_set("context", k, v, "logger-default")
    out = {}
    for r in state_get("context"):
        v = r["value"]
        if v.startswith("file:"):
            path, _, sec = v[5:].partition("#")
            try:
                t = Path(path).expanduser().read_text(encoding="utf-8")
                if sec:
                    t = t.split(f"## {sec}", 1)[1].split("\n## ", 1)[0]
                v = t.strip()
            except Exception as e:
                v = f"(unreadable {v}: {type(e).__name__})"
        out[r["key"]] = v
    return out


def call_log(tool, summary="", ok=1, project=None, session=None):
    """one tool call, as the PostToolUse hook writes it (any session, any account)"""
    c = db()
    c.execute("INSERT INTO calls (at, session, account, project, tool, summary, ok) VALUES (?,?,?,?,?,?,?)",
              (time.time(), who(session), account(), project or os.getcwd(), tool, summary[:300], int(ok)))
    c.commit()
    return {"ok": True}


def calls_recent(n=50, tool="", query="", session=""):
    """the latest tool calls of every session (or one tool / text / session): what was done, by whom, when"""
    q, a = "SELECT * FROM calls WHERE 1=1", []
    if tool: q += " AND tool LIKE ?"; a.append(f"%{tool}%")
    if query: q += " AND summary LIKE ?"; a.append(f"%{query}%")
    if session: q += " AND session=?"; a.append(session)
    rows = db().execute(q + " ORDER BY at DESC LIMIT ?", a + [n]).fetchall()
    return [dict(r, at=iso(r["at"])) for r in rows]


OPS = {"goal_set": goal_set, "goal_get": goal_get, "goal_done": goal_done, "log_write": log_write, "log_span": log_span, "log_list": log_list, "log_read": log_read, "heartbeat": heartbeat,
       "sessions": sessions, "task_start": task_start, "task_end": task_end, "time_context": time_context,
       "state_set": state_set, "state_get": state_get, "state_del": state_del, "calls_recent": calls_recent, "call_log": call_log}


def _accounts(name, mod="accounts"):
    """a function of a module next to this file (accounts.py, timers.py) as an MCP tool (same arguments and description)"""
    sys.path.insert(0, str(Path(__file__).parent))
    f = getattr(__import__(mod), name)
    def op(**k): return f(**k)
    op.__doc__, op.__signature__ = f.__doc__, __import__("inspect").signature(f)
    return op


for _n, _f in (("accounts", "listing"), ("account_add", "add"), ("account_del", "remove"), ("limit_hit", "limit_hit")):
    OPS[_n] = _accounts(_f)
for _n, _f in (("timer_set", "set_timer"), ("timer_list", "list_timers"), ("timer_del", "del_timer")):
    OPS[_n] = _accounts(_f, "timers")


# ---------------------------------------------------------------- MCP server

def serve():
    """the MCP protocol (JSON-RPC 2.0 over stdin/stdout), by hand: no library, so no version can break it"""
    import inspect
    instructions = ("CRITICAL shared memory (also holds the USER GOAL: goal_set on every new goal with their words + your meaning; goal_get whenever you cannot recall it word for word) for every Claude session on this PC. At session start: sessions() to see who else "
                    "works where, time_context() to know the time, log_span()/log_list() to recall. At every task switch, "
                    "notification or milestone: log_write() a short note and heartbeat() what you now do and which files you "
                    "touch; task_start()/task_end() around each task. Never edit files another alive session lists. SUPREME MEMORY: "
                    "state_set/state_get keep live things (schedules local+cloud, accounts, jobs, repos, standing facts) for both accounts; "
                    "calls_recent shows every tool call any session made.")

    def schema(f):
        props, req = {}, []
        for n, p in inspect.signature(f).parameters.items():
            d = p.default
            t = "integer" if isinstance(d, int) and not isinstance(d, bool) else "number" if isinstance(d, float) else \
                "boolean" if isinstance(d, bool) else "string"
            props[n] = {"type": t} if n != "ids" else {"type": "string", "description": "ids, comma or space separated"}
            if d is inspect.Parameter.empty:
                req.append(n)
        return {"type": "object", "properties": props, "required": req}

    tools = [{"name": n, "description": (f.__doc__ or n).strip(), "inputSchema": schema(f)} for n, f in OPS.items()]
    out = sys.stdout

    def send(msg):
        out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        out.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            m = json.loads(line)
        except ValueError:
            continue
        i, meth = m.get("id"), m.get("method")
        if i is None:  # a notification: nothing to answer
            continue
        if meth == "initialize":
            r = {"protocolVersion": m.get("params", {}).get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                 "serverInfo": {"name": "logger", "version": "1.0"}, "instructions": instructions}
        elif meth == "tools/list":
            r = {"tools": tools}
        elif meth == "tools/call":
            p = m.get("params", {})
            try:
                res = OPS[p["name"]](**(p.get("arguments") or {}))
                r = {"content": [{"type": "text", "text": json.dumps(res, indent=1, ensure_ascii=False)}]}
            except Exception as e:
                r = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        elif meth == "ping":
            r = {}
        else:
            send({"jsonrpc": "2.0", "id": i, "error": {"code": -32601, "message": f"unknown method {meth}"}})
            continue
        send({"jsonrpc": "2.0", "id": i, "result": r})


# ---------------------------------------------------------------- command line

def cli(argv):
    a = argparse.ArgumentParser(prog="logger", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--session", help="your session id (default: $CLAUDE_SESSION_ID, $LOGGER_SESSION, or the parent process)")
    s = a.add_subparsers(dest="cmd", required=True)
    s.add_parser("serve", help="run as the MCP server")
    w = s.add_parser("write", help="write a log"); w.add_argument("title"); w.add_argument("body", nargs="?", default=""); w.add_argument("--project"); w.add_argument("--tags", default="")
    sp = s.add_parser("span", help="first/last log dates and logs per day"); sp.add_argument("--query", default=""); sp.add_argument("--project", default="")
    l = s.add_parser("list", help="titles in a day or day zone (YYYY-MM-DD or A..B)"); l.add_argument("days"); l.add_argument("--query", default=""); l.add_argument("--project", default="")
    r = s.add_parser("read", help="read logs by id"); r.add_argument("ids", nargs="+")
    h = s.add_parser("heartbeat", help="say where you work and on what"); h.add_argument("doing"); h.add_argument("--project"); h.add_argument("--files", default="")
    se = s.add_parser("sessions", help="alive and recent sessions"); se.add_argument("--hours", type=float, default=24)
    ts = s.add_parser("start", help="start a task"); ts.add_argument("title"); ts.add_argument("--project")
    te = s.add_parser("end", help="end a task (default: your newest open one)"); te.add_argument("task", nargs="?", type=int); te.add_argument("--outcome", default="done")
    tc = s.add_parser("time", help="time context: now and your n latest tasks"); tc.add_argument("n", nargs="?", type=int, default=10); tc.add_argument("--all", action="store_true")
    gs = s.add_parser("goal", help="save the user's goal: their words + your meaning"); gs.add_argument("words"); gs.add_argument("meaning"); gs.add_argument("--project")
    gg = s.add_parser("goals", help="open user goals (words + meaning)"); gg.add_argument("--project", default=""); gg.add_argument("--all", action="store_true")
    gd = s.add_parser("goal-done", help="mark a goal finished"); gd.add_argument("goal", type=int)
    ss = s.add_parser("state", help="save a live thing: KIND KEY VALUE"); ss.add_argument("kind"); ss.add_argument("key"); ss.add_argument("value")
    sg = s.add_parser("states", help="read live things"); sg.add_argument("kind", nargs="?", default=""); sg.add_argument("key", nargs="?", default=""); sg.add_argument("--query", default="")
    sd = s.add_parser("state-del", help="remove a live thing"); sd.add_argument("kind"); sd.add_argument("key")
    cl = s.add_parser("call", help="log a tool call"); cl.add_argument("tool"); cl.add_argument("summary", nargs="?", default=""); cl.add_argument("--fail", action="store_true")
    cr = s.add_parser("calls", help="latest tool calls"); cr.add_argument("n", nargs="?", type=int, default=50); cr.add_argument("--tool", default=""); cr.add_argument("--query", default="")
    s.add_parser("context", help="the enforced context printed with every prompt (set: state context KEY VALUE)")
    s.add_parser("accounts", help="Claude accounts in the rotation: active, free, free again at")
    aa = s.add_parser("account-add", help="add an account (its e-mail) to the rotation"); aa.add_argument("email")
    ad = s.add_parser("account-del", help="remove an account from the rotation"); ad.add_argument("email")
    tm = s.add_parser("timer", help="message Claude at a PC-clock time or after a countdown: WHEN MESSAGE [--repeat R] (see timers.py)"); tm.add_argument("when"); tm.add_argument("message"); tm.add_argument("--repeat", default="")
    s.add_parser("timers", help="every timer and its next firing (local PC time)")
    tdl = s.add_parser("timer-del", help="remove a timer"); tdl.add_argument("timer")
    td = s.add_parser("timers-due", help="timers due now (taken: moved on or removed)"); td.add_argument("--peek", action="store_true")
    s.add_parser("timer-watch", help="wait for this session's next due timer, print it, end (run it as a Monitor: it wakes Claude)")
    s.add_parser("limit-hit", help="the signed-in account reached its usage limit: mark it, name the next free one")
    o = a.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).parent))
    import accounts, timers
    if o.cmd == "serve":
        return serve()
    S = o.session
    out = {"write": lambda: log_write(o.title, o.body, S, o.project, o.tags), "span": lambda: log_span(o.query, o.project),
           "list": lambda: log_list(o.days, o.query, o.project), "read": lambda: log_read(o.ids),
           "heartbeat": lambda: heartbeat(o.doing, o.project, o.files, S), "sessions": lambda: sessions(o.hours),
           "start": lambda: task_start(o.title, o.project, S), "end": lambda: task_end(o.task, o.outcome, S),
           "time": lambda: time_context(o.n, S, o.all),
           "goal": lambda: goal_set(o.words, o.meaning, o.project, S), "goals": lambda: goal_get(o.project, S, o.all),
           "goal-done": lambda: goal_done(o.goal),
           "state": lambda: state_set(o.kind, o.key, o.value, S), "states": lambda: state_get(o.kind, o.key, o.query),
           "state-del": lambda: state_del(o.kind, o.key), "call": lambda: call_log(o.tool, o.summary, not o.fail, None, S),
           "calls": lambda: calls_recent(o.n, o.tool, o.query), "context": lambda: context(),
           "accounts": lambda: accounts.listing(), "account-add": lambda: accounts.add(o.email),
           "account-del": lambda: accounts.remove(o.email), "limit-hit": lambda: accounts.limit_hit(),
           "timer": lambda: timers.set_timer(o.when, o.message, o.repeat, S), "timers": lambda: timers.list_timers(),
           "timer-del": lambda: timers.del_timer(o.timer), "timers-due": lambda: timers.due(who(S), not o.peek),
           "timer-watch": lambda: timers.watch(who(S))}[o.cmd]()
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    cli(sys.argv[1:])

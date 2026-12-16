"""Stop hook (owner's orders 2026-12-15). On every attempt to end a turn:
- an open goal of this folder with no running job behind it -> refused: continue that goal (named, with its words);
- every open goal has a job running -> allowed (waiting is not stopping), after one reminder of the mid-task rules;
- a goal of this folder finished in the last day and nothing running -> allowed after one reminder of the end-of-task rules.
Ways out: ~/.claude/hooks/ASKED (written just before a real question) or ~/.claude/hooks/ALLOW_STOP (the owner)."""
OUTSIDE = ('release-ready', 'gpu-rig', 'owner')   # waits no job here can end: a release, hardware this PC lacks, the owner
import json, os, sqlite3, subprocess, sys, time
H = os.path.dirname(os.path.abspath(__file__))
C = os.path.dirname(H)
DB = os.path.join(C, "logger", "logger.db")


def section(name):
    try:
        t = open(os.path.join(H, "directives.md"), encoding="utf-8").read()
        return t.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0].strip()
    except Exception:
        return ""


def mine(session, sid):
    """a goal belongs to the session that set it (owner's order 2026-12-17: session side, never folder side, so
    scheduled runs and other sessions in the same folder are never trapped by this session's goals)"""
    return bool(sid) and session == sid


def out_of_usage(path):
    """the account's usage limit was reached: stopping is forced, so never push (owner's order 2026-12-17)"""
    try:
        with open(path, encoding="utf-8") as f:
            tail = f.readlines()[-12:]
    except Exception:
        return False
    import re   # only the app's own error message counts (isApiErrorMessage, model <synthetic>): words in a reply never do
    return any('"isApiErrorMessage":true' in l and re.search(r"usage limit|limit reached|out of (extra )?usage|hit your limit", l, re.I) for l in tail)


def log(sid, cwd, title, body):
    try:
        with sqlite3.connect(DB) as c:
            c.execute("INSERT INTO logs (at, session, project, title, body, tags) VALUES (?,?,?,?,?,?)", (time.time(), sid, cwd, title, body, "keep_going"))
    except Exception:
        pass


def block(reason):
    print(json.dumps({"decision": "block", "reason": reason}))


def main():
    try:
        ev = json.load(sys.stdin)
    except Exception:
        ev = {}
    if os.path.exists(os.path.join(H, "ALLOW_STOP")):
        return
    asked = os.path.join(H, "ASKED")
    if os.path.exists(asked):
        os.remove(asked)
        return
    if out_of_usage(ev.get("transcript_path") or ""):
        log(str(ev.get("session_id", "")), os.getcwd(), "stop allowed", "usage limit reached")
        try:   # mark this account limited (logger/accounts.py)
            sys.path.insert(0, os.path.join(C, "logger")); import accounts; accounts.limit_hit()
        except Exception:
            pass
        return
    again = bool(ev.get("stop_hook_active"))
    sid = str(ev.get("session_id", ""))
    pf = os.path.join(H, f"prompt-{sid[:12]}")   # an owner message not yet put on the to-do list (prompt_memory.py)
    if os.path.exists(pf):
        try:
            asked_at = float(open(pf).read() or 0)
            with sqlite3.connect(DB) as c:
                noted = c.execute("SELECT 1 FROM state WHERE kind='todo' AND at>=? UNION SELECT 1 FROM goals WHERE at>=? "
                                  "UNION SELECT 1 FROM logs WHERE at>=? AND tags NOT LIKE '%keep_going%' LIMIT 1", (asked_at,) * 3).fetchone()
        except Exception:
            noted = True
        if noted:
            os.remove(pf)
        else:
            log(sid, os.getcwd(), "stop refused", "owner message not on the to-do list")
            block("Do not stop: the owner's last message is not on the to-do list yet. Add each goal or task in it now "
                  "(logger.py goal \"words\" \"meaning\" / logger.py state todo 'goal N/what' 'step; waits: JOB'); if it asks nothing new, "
                  "say so with logger.py write. Then do every todo that waits on no running job.")
            return
    cwd = os.path.normcase(os.path.abspath(ev.get("cwd") or os.getcwd()))
    try:
        with sqlite3.connect(DB) as c:
            goals = c.execute("SELECT id, words, meaning, project, done, session FROM goals").fetchall()
    except Exception:
        return                                   # no logger: never trap a session
    try:
        running = json.loads(subprocess.run([sys.executable, os.path.join(C, "jobs", "jobs.py"), "running-goals"],
                                            capture_output=True, text=True, timeout=30).stdout or "{}")
    except Exception:
        running = {}
    busy = {}
    for job, g in running.items():
        busy.setdefault(g, []).append(job)
    open_ = [g for g in goals if g[4] is None and mine(g[5], sid)]
    idle = [g for g in open_ if g[0] not in busy]
    waiting = [g for g in open_ if g[0] in busy]
    if idle:
        g = idle[0]
        w = "; ".join(f"goal {x[0]} waits on {', '.join(busy[x[0]])}" for x in waiting)
        log(sid, cwd, "stop refused", f"goal {g[0]} open with nothing running")
        block(f"Do not stop: goal {g[0]} is open and nothing runs for it. Owner's words: \"{g[1]}\". Done means: {g[2]}."
              + (f" (Meanwhile {w}.)" if w else "") + (f" Other open goals here: {', '.join(str(x[0]) for x in idle[1:])}." if idle[1:] else "")
              + " Continue it now; logger goal_done only when it is completely finished.\nMid-task rules:\n" + section("MID"))
        return
    # owner's order 2026-12-16: a running job is no excuse when other work is listed. Todos live in logger state
    # (kind 'todo', key 'goal N/what', value = the step, optionally 'waits: JOB'); any todo whose job is not running blocks
    try:
        with sqlite3.connect(DB) as c:
            todos = c.execute("SELECT key, value FROM state WHERE kind='todo'").fetchall()
    except Exception:
        todos = []
    ids = {str(g[0]) for g in open_}
    free = [(k, v) for k, v in todos if k.split("/", 1)[0].replace("goal ", "").strip() in ids
            and not any(f"waits: {j}" in v for j in running) and not any(f"waits: {w}" in v for w in OUTSIDE)]
    if free:
        log(sid, cwd, "stop refused", f"todo {free[0][0]} can run now")
        block("Do not stop: there is work that does not wait on any running job. Next: " + "; ".join(f"[{k}] {v}" for k, v in free[:5])
              + ". Do it now; when a step is done: logger.py state-del todo KEY (add new ones with logger.py state todo 'goal N/what' 'step')."
              + "\nMid-task rules:\n" + section("MID"))
        return
    if waiting:
        seen = os.path.join(H, "waited-" + __import__("hashlib").md5(",".join(sorted(running)).encode()).hexdigest()[:10])   # once per set of running jobs
        if not again and not os.path.exists(seen):
            for f in os.listdir(H):
                if f.startswith("waited-"): os.remove(os.path.join(H, f))
            open(seen, "w").close()
            held = [(k, v) for k, v in todos if k.split("/", 1)[0].replace("goal ", "").strip() in ids]
            block("Waiting is allowed (" + "; ".join(f"goal {x[0]}: {', '.join(busy[x[0]])}" for x in waiting)
                  + "). Every todo below says it waits. Check each: if ANY part of one does not need what it waits on, split it "
                  "(the free part becomes its own todo) and do that part now. Todos:\n" + "\n".join(f"- [{k}] {v[:200]}" for k, v in held)
                  + "\nIf none has a free part and the mid-task rules are kept, end the turn.\n" + section("MID"))
        return
    # owner's order 2026-12-16: a FINAL goal (logger state kind 'final', key = the session that set it: conversation side, never folder side, owner 2026-12-16) outlives the goals
    # under it: with no open goal of this session left, the next step toward it must be set as a new goal
    if not open_:
        try:
            with sqlite3.connect(DB) as c:
                fin = [r for r in c.execute("SELECT key, value FROM state WHERE kind='final'").fetchall() if mine(r[0], sid)]
        except Exception:
            fin = []
        if fin:
            log(sid, cwd, "stop refused", f"final goal open: {fin[0][0]}")
            block(f"Do not stop: the final goal of this conversation is still open: \"{fin[0][1]}\". Set the next goal toward it "
                  "(logger.py goal \"WORDS\" \"MEANING\") with its full todo list, then work on it. When the final goal is "
                  f"truly reached: logger.py state-del final \"{fin[0][0]}\".\nMid-task rules:\n" + section("MID"))
            return
    recent = [g for g in goals if g[4] and mine(g[5], sid) and time.time() - g[4] < 86400]
    if recent and not again and not running:
        flag = os.path.join(H, f"ended-{recent[-1][0]}")
        if not os.path.exists(flag):
            open(flag, "w").close()
            block(f"Goal {recent[-1][0]} is marked done. End-of-task rules, check each before the final report:\n" + section("END"))


main()

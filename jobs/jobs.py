"""Detached job runner + registry: jobs keep running if Claude Code is closed; Claude only watches.
  jobs.py run NAME --goal N [--cwd DIR] [--low] -- COMMAND...   start detached (own process group, no Claude parent), log + exit
                                                        file; N = the open logger goal it serves (required: no job without a goal)
  jobs.py ls [--all]                                    every job and its state (running / done / failed / lost)
  jobs.py status NAME                                   details and the log's last lines
  jobs.py tail NAME [N]                                 last N log lines
  jobs.py done NAME                                     exit 0 when finished (for a watcher loop), 1 while running
  jobs.py rearm                                         prints, for each running job, the Monitor command that watches it
  jobs.py forget NAME                                   drop a finished job from the registry
State lives in ~/.claude/jobs/: registry.json, NAME.log, NAME.exit (written by the wrapper when the command ends)."""
import json, os, sqlite3, subprocess, sys, time
from pathlib import Path

HOME = Path.home() / ".claude" / "jobs"
REG = HOME / "registry.json"


DB = Path.home() / ".claude" / "logger" / "logger.db"


def open_goals():
    """{id: words} of every goal not yet done (logger)"""
    try:
        with sqlite3.connect(DB) as c:
            return {r[0]: r[1] for r in c.execute("SELECT id, words FROM goals WHERE done IS NULL")}
    except Exception:
        return {}


def load():
    try:
        return json.loads(REG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(r):
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(".tmp"); tmp.write_text(json.dumps(r, indent=1), encoding="utf-8"); os.replace(tmp, REG)


def alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0); return True
    except OSError:
        return False


def state(name, j):
    ex = HOME / f"{name}.exit"
    if ex.exists():
        code = ex.read_text().strip()
        return ("done" if code == "0" else f"failed (exit {code})")
    return "running" if alive(j.get("pid")) else "lost (the runner died without an exit code)"


def wrap(name):
    j = load()[name]
    log = open(HOME / f"{name}.log", "ab")
    flags = 0x00004000 if j.get("low") and os.name == "nt" else 0   # BELOW_NORMAL_PRIORITY_CLASS
    p = subprocess.Popen(j["cmd"], shell=True, cwd=j["cwd"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    r = load(); r[name]["child"] = p.pid; save(r)
    code = p.wait()
    (HOME / f"{name}.exit").write_text(str(code))
    r = load(); r[name]["ended"] = time.strftime("%Y-%m-%d %H:%M:%S"); save(r)


def main(a):
    HOME.mkdir(parents=True, exist_ok=True)
    if not a:
        print(__doc__); return 0
    c = a[0]
    if c == "_wrap":
        wrap(a[1]); return 0
    if c == "run":
        name = a[1]; rest = a[2:]
        cwd, low, goal = os.getcwd(), False, None
        while rest and rest[0] != "--":
            if rest[0] == "--cwd": cwd = rest[1]; rest = rest[2:]
            elif rest[0] == "--goal": goal = int(rest[1]); rest = rest[2:]
            elif rest[0] == "--low": low = True; rest = rest[1:]
            else: raise SystemExit(f"unknown option {rest[0]}")
        cmd = " ".join(rest[1:]) if len(rest) > 1 else ""
        if not cmd: raise SystemExit("give the command after --")
        if goal is None or goal not in open_goals():
            raise SystemExit(f"every job serves an open goal: --goal N (open goals: {sorted(open_goals())}; set one with logger goal_set)")
        r = load()
        if name in r and state(name, r[name]) == "running": raise SystemExit(f"job {name} is still running")
        for f in (HOME / f"{name}.exit", HOME / f"{name}.log"):
            if f.exists(): f.unlink()
        r[name] = {"cmd": cmd, "cwd": cwd, "low": low, "goal": goal, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "log": str(HOME / f"{name}.log")}
        save(r)
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200 | 0x01000000   # DETACHED_PROCESS | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
        try:
            p = subprocess.Popen([sys.executable, __file__, "_wrap", name], creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        except OSError:   # the parent's job object forbids breakaway: still detached and in its own group
            p = subprocess.Popen([sys.executable, __file__, "_wrap", name], creationflags=(flags & ~0x01000000) if os.name == "nt" else 0, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        r = load(); r[name]["pid"] = p.pid; save(r)
        print(f"started {name} (runner pid {p.pid}); log {HOME / (name + '.log')}")
        return 0
    r = load()
    if c == "ls":
        for n, j in r.items():
            s = state(n, j)
            if "--all" in a or s == "running" or s.startswith("lost"):
                print(f"{n:24} {s:34} goal {j.get('goal', '-')!s:4} started {j['started']}  {j['cmd'][:70]}")
        return 0
    if c == "running-goals":   # (for the Stop hook) the goal of every running job, as JSON {job: goal}
        print(json.dumps({n: j.get("goal") for n, j in r.items() if state(n, j) == "running"})); return 0
    if c == "rearm":
        for n, j in r.items():
            if state(n, j) == "running":
                print(f"{n}: Monitor command -> until python {Path(__file__).as_posix()} done {n}; do sleep 15; done; python {Path(__file__).as_posix()} status {n}")
            elif state(n, j) != "done" and not state(n, j).startswith("failed"):
                print(f"{n}: {state(n, j)}")
        return 0
    n = a[1] if len(a) > 1 else None
    if n not in r: raise SystemExit(f"no job named {n}")
    j = r[n]
    if c == "done":
        return 0 if state(n, j) != "running" else 1
    if c == "tail":
        k = int(a[2]) if len(a) > 2 else 20
        print("\n".join(Path(j["log"]).read_text(encoding="utf-8", errors="replace").splitlines()[-k:])); return 0
    if c == "status":
        print(json.dumps(j | {"state": state(n, j)}, indent=1)); print("--- log tail ---")
        main(["tail", n, "15"]); return 0
    if c == "forget":
        if state(n, j) == "running": raise SystemExit("still running")
        r.pop(n); save(r); return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

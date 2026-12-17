"""Detached job runner + registry: jobs keep running if Claude Code is closed; Claude only watches.
  jobs.py run NAME --goal N [--cwd DIR] [--low] -- COMMAND...   start detached (own process group, no Claude parent), log + exit
                                                        file; N = the open logger goal it serves (required: no job without a goal)
      --low = a heavy job, run at low priority through the smart queue: one heavy job always runs; more start only
      while the PC's CPU, RAM and GPU all stay under 60% (the 90th percentile of the last 30 s, the owner's own use,
      e.g. a game, included); when the PC gets busier than that, the newest heavy jobs pause until it calms down.
  jobs.py load                                          the PC's load now, as the queue sees it
  jobs.py ls [--all]                                    every job and its state (running / done / failed / lost)
  jobs.py status NAME                                   details and the log's last lines
  jobs.py tail NAME [N]                                 last N log lines
  jobs.py done NAME                                     exit 0 when finished (for a watcher loop), 1 while running;
                                                        a HUNG job also gives 0, with a HANG line naming it and its log
  jobs.py hangs                                         every running job that looks hung (exit 1 if any)
      hung = running (not queued or paused by the queue), no new log output for JOBS_HANG_MIN minutes (default 20),
      and its whole process tree used under 1 s of CPU in 5 s: a REPL waiting for input, a wait on a job that never
      ends, a deadlock. A long silent compile still uses CPU, so it is not hung.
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
    for _ in range(50):   # (a writer may be replacing the file this instant: read again, never mistake it for empty)
        try:
            return json.loads(REG.read_text(encoding="utf-8")) if REG.exists() else {}
        except (OSError, ValueError):
            time.sleep(0.1)
    raise SystemExit(f"{REG} can not be read")


class _Lock:
    """one writer of the registry at a time (many queued jobs write their state)"""
    def __enter__(s):
        HOME.mkdir(parents=True, exist_ok=True)
        s.f = open(HOME / "registry.lock", "a+")
        if os.name == "nt":
            import msvcrt
            while True:
                try: s.f.seek(0); msvcrt.locking(s.f.fileno(), msvcrt.LK_LOCK, 1); break
                except OSError: pass
        else:
            import fcntl; fcntl.flock(s.f, fcntl.LOCK_EX)
    def __exit__(s, *e):
        if os.name == "nt":
            import msvcrt; s.f.seek(0); msvcrt.locking(s.f.fileno(), msvcrt.LK_UNLCK, 1)
        s.f.close()


def save(r):
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(f".{os.getpid()}.tmp"); tmp.write_text(json.dumps(r, indent=1), encoding="utf-8")
    for _ in range(50):
        try: os.replace(tmp, REG); return
        except PermissionError: time.sleep(0.1)   # (Windows: a reader holds it open this instant)
    raise SystemExit(f"{REG} can not be written")


def update(name, **kw):
    """change one job's entry, read and written under the lock"""
    with _Lock():
        r = load()
        if name in r: r[name].update(kw); save(r)


def alive(pid):
    if not pid:
        return False
    import psutil   # (asks Windows directly: no helper program, so no window ever opens)
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def state(name, j):
    ex = HOME / f"{name}.exit"
    if ex.exists():
        code = ex.read_text().strip()
        return ("done" if code == "0" else f"failed (exit {code})")
    return "running" if alive(j.get("pid")) else "lost (the runner died without an exit code)"


HANG_MIN = float(os.environ.get("JOBS_HANG_MIN", 20))


def hung(name, j):
    """why the job looks hung, or None (see the doc: silent log for HANG_MIN minutes AND an idle process tree)"""
    if state(name, j) != "running" or j.get("queued") or j.get("paused") or j.get("starting") or not j.get("child"): return None
    log = Path(j["log"])   # silent since the last output, or since the job last (re)started working (queue and pauses do not count)
    since = max(log.stat().st_mtime if log.exists() else 0, j.get("woke", 0), time.mktime(time.strptime(j["started"], "%Y-%m-%d %H:%M:%S")))
    quiet = (time.time() - since) / 60
    if quiet < HANG_MIN: return None
    import psutil
    try:
        top = psutil.Process(j["child"])
    except psutil.Error:
        return None
    def cpu():
        t = {}
        for q in [top, *top.children(recursive=True)]:
            try: c = q.cpu_times(); t[q.pid] = c.user + c.system
            except psutil.Error: pass
        return t
    a = cpu(); time.sleep(5); b = cpu()
    if set(a) != set(b): return None   # a process started or ended: it is moving
    used = sum(b[k] - a[k] for k in b)
    if used >= 1.0: return None
    last = next((l for l in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()) if l.strip()), "(empty log)") if log.exists() else "(no log)"
    return f"HANG: job {name} (goal {j.get('goal')}) has written nothing for {quiet:.0f} min and its processes are idle ({used:.1f} s CPU in 5 s). Log: {log}  last line: {last[:200]}"


LIMIT, CALM, WINDOW = float(os.environ.get("JOBS_LIMIT", 60)), float(os.environ.get("JOBS_CALM", 50)), 30   # % busy above which no new heavy job starts / paused ones resume below; seconds


def gpu():
    """% of the GPU's 3D engine in use (all programs), from Windows' own counters; 0 when they can not be read"""
    if os.name != "nt": return 0.0
    try:
        row = subprocess.run(["typeperf", r"\GPU Engine(*engtype_3D)\Utilization Percentage", "-sc", "1"], capture_output=True, text=True, timeout=20, creationflags=0x08000000).stdout.splitlines()
        vals = next(l for l in row if l.startswith('"') and not l.startswith('"(PDH')).split(",")[1:]
        return min(100.0, sum(float(v.strip('"') or 0) for v in vals))
    except Exception:
        return 0.0


def busy(seconds=WINDOW):
    """the highest of CPU, RAM and GPU use, as the 90th percentile of samples over `seconds` (a short spike does not
    count; a game running all along does)"""
    import psutil
    cpu, gp = [], []
    end = time.time() + seconds
    while time.time() < end:
        cpu.append(psutil.cpu_percent(interval=2)); gp.append(gpu())
    p90 = lambda xs: sorted(xs)[int(0.9 * (len(xs) - 1))]
    return max(p90(cpu), psutil.virtual_memory().percent, p90(gp)), p90(cpu), psutil.virtual_memory().percent, p90(gp)


def heavy_running(r, me):
    """the other heavy jobs that are running now (not queued, not paused), oldest first"""
    return sorted((n for n, j in r.items() if n != me and j.get("low") and j.get("child") and not j.get("paused") and state(n, j) == "running"),
                  key=lambda n: r[n]["started"])


def wrap(name):
    j = load()[name]
    if j.get("low"):   # the smart queue: wait until this is the only heavy job, or the PC has room
        update(name, queued=True)
        while True:   # one job leaves the queue at a time (claimed under the lock), so jobs queued together never all start together
            b = busy() if heavy_running(load(), name) or any(load()[n].get("starting") for n in load() if n != name) else (0,)
            with _Lock():
                r = load()
                free = not any(r[n].get("starting") and state(n, r[n]) == "running" for n in r if n != name)
                if free and (not heavy_running(r, name) or b[0] < LIMIT):
                    r[name].update(queued=False, starting=True, woke=time.time(), load=round(b[0])); save(r); break
            update(name, load=round(b[0]))
            time.sleep(2)
    log = open(HOME / f"{name}.log", "ab")
    flags = 0x00004000 if j.get("low") and os.name == "nt" else 0   # BELOW_NORMAL_PRIORITY_CLASS
    p = subprocess.Popen(j["cmd"], shell=True, cwd=j["cwd"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags | (0x08000000 if os.name == "nt" else 0))
    update(name, child=p.pid)
    if j.get("low"):
        try: p.wait(timeout=WINDOW)
        except subprocess.TimeoutExpired: pass
        update(name, starting=False)   # (the next job measures the PC with this one running)
        code = keep_cool(name, p)
    else:
        code = p.wait()
    (HOME / f"{name}.exit").write_text(str(code))
    update(name, ended=time.strftime("%Y-%m-%d %H:%M:%S"))


def keep_cool(name, p):
    """while the job runs: when the PC is busier than LIMIT and this is not the oldest heavy job, pause it (and all it
    started) until the PC is under CALM again; the oldest heavy job always keeps going"""
    import psutil
    try: me = psutil.Process(p.pid)
    except psutil.Error: return p.wait()   # (already ended)
    while p.poll() is None:
        b = busy(10)
        r = load(); others = heavy_running(r, name); paused = r[name].get("paused")
        oldest = not others or r[name]["started"] <= r[others[0]]["started"]
        go = (not paused and b[0] > LIMIT and not oldest) or (paused and (b[0] < CALM or not others))
        if go:
            try: tree = [me, *me.children(recursive=True)]
            except psutil.Error: break      # (the job ended between the check and here: no runner crash, its exit code is kept)
            for q in tree:
                try: q.resume() if paused else q.suspend()
                except psutil.Error: pass
            update(name, paused=not paused, load=round(b[0]), **({"woke": time.time()} if paused else {}))
    return p.wait()


def main(a):
    HOME.mkdir(parents=True, exist_ok=True)
    if not a:
        print(__doc__); return 0
    c = a[0]
    if c == "load":
        b = busy(10); print(f"busy {b[0]:.0f}% (CPU {b[1]:.0f}%, RAM {b[2]:.0f}%, GPU {b[3]:.0f}%); new heavy jobs start under {LIMIT:.0f}%"); return 0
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
        with _Lock():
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
            p = subprocess.Popen([sys.executable, __file__, "_wrap", name], creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(HOME / f"{name}.runner.log", "ab"), close_fds=True)
        except OSError:   # the parent's job object forbids breakaway: still detached and in its own group
            p = subprocess.Popen([sys.executable, __file__, "_wrap", name], creationflags=(flags & ~0x01000000) if os.name == "nt" else 0, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(HOME / f"{name}.runner.log", "ab"), close_fds=True)
        update(name, pid=p.pid)
        print(f"started {name} (runner pid {p.pid}); log {HOME / (name + '.log')}")
        return 0
    r = load()
    if c == "ls":
        for n, j in r.items():
            s = state(n, j)
            if s == "running" and j.get("queued"): s = f"queued (PC {j.get('load', '?')}% busy)"
            elif s == "running" and j.get("paused"): s = f"paused (PC {j.get('load', '?')}% busy)"
            if "--all" in a or s.startswith(("running", "queued", "paused", "lost")):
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
    if c == "hangs":
        hs = [h for x, y in r.items() if (h := hung(x, y))]
        print("\n".join(hs) or "no hung jobs"); return 1 if hs else 0
    n = a[1] if len(a) > 1 else None
    if n not in r: raise SystemExit(f"no job named {n}")
    j = r[n]
    if c == "done":
        if state(n, j) != "running": return 0
        h = hung(n, j)
        if h: print(h); return 0   # (wakes the watcher: it points at the job)
        return 1
    if c == "tail":
        k = int(a[2]) if len(a) > 2 else 20
        print("\n".join(Path(j["log"]).read_text(encoding="utf-8", errors="replace").splitlines()[-k:])); return 0
    if c == "status":
        print(json.dumps(j | {"state": state(n, j)}, indent=1)); print("--- log tail ---")
        main(["tail", n, "15"]); return 0
    if c == "forget":
        if state(n, j) == "running": raise SystemExit("still running")
        with _Lock():
            r = load(); r.pop(n, None); save(r)
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

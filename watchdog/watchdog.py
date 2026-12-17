"""PC safety watchdog: runs hidden from logon, keeps the PC usable whatever background work does.

1. Storm guard (always on): when one program is started over and over (e.g. hundreds of console windows), the
   newest copies are stopped and a notice is shown. Programs that normally run many copies (browsers, Windows itself)
   are left alone.
2. Safety mode: keeps a piece of the PC for the owner. While on, background jobs (~/.claude/jobs) run only on all
   cores but RESERVE, at idle priority, and the newest heavy ones pause when RAM passes 90%.
   Switch: python watchdog.py on | off | auto   (auto, the default: on while the PC is over 85% busy, off when calm)
   python watchdog.py status   shows the mode and the last actions.
Log: ~/.claude/watchdog/watchdog.log"""
import json, os, sys, time
from collections import defaultdict, deque
from pathlib import Path
import psutil

HOME = Path.home() / ".claude" / "watchdog"
MODE, LOG = HOME / "mode.txt", HOME / "watchdog.log"
REG = Path.home() / ".claude" / "jobs" / "registry.json"
RESERVE = 2                       # cores kept free for the owner in safety mode
STORM_NEW, STORM_SECONDS, STORM_KEEP = 40, 20, 10   # 40 new copies of one program in 20 s = a storm; keep the 10 oldest
MANY_OK = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "svchost.exe", "runtimebroker.exe",
           "code.exe", "claude.exe", "electron.exe", "steamwebhelper.exe", "discord.exe", "system", "registry",
           "csrss.exe", "wininit.exe", "smss.exe", "services.exe", "lsass.exe", "dwm.exe", "explorer.exe"}
BUSY_ON, BUSY_OFF = 85.0, 60.0


def log(msg):
    HOME.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f: f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    lines = LOG.read_text(encoding="utf-8").splitlines()
    if len(lines) > 20000: LOG.write_text("\n".join(lines[-10000:]) + "\n", encoding="utf-8")


def notify(msg):
    try:   # a Windows notice, no window left open
        import subprocess
        ps = ("[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]>$null;"
              "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);"
              f"$x.GetElementsByTagName('text')[0].AppendChild($x.CreateTextNode('PC watchdog: {msg[:180]}'))>$null;"
              "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('PC watchdog').Show([Windows.UI.Notifications.ToastNotification]::new($x))")
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-c", ps], creationflags=0x08000000)
    except Exception:
        pass


def snapshot(why=""):
    """one log line: CPU, RAM, and the 5 processes using the most CPU and RAM now (what was going on, for later)"""
    ps = list(psutil.process_iter(["name", "memory_info"]))
    for q in ps:
        try: q.cpu_percent(None)
        except psutil.Error: pass
    time.sleep(1)
    rows = []
    for q in ps:
        try:
            if q.pid: rows.append((q.cpu_percent(None), q.info["memory_info"].rss / 1e9, q.info["name"]))   # (pid 0 = idle time, not a program)
        except (psutil.Error, AttributeError): pass
    cpu = ", ".join(f"{n} {c:.0f}%" for c, _, n in sorted(rows, reverse=True)[:5])
    ram = ", ".join(f"{n} {g:.1f}GB" for _, g, n in sorted(rows, key=lambda r: -r[1])[:5])
    log(f"{why}CPU {psutil.cpu_percent():.0f}% RAM {psutil.virtual_memory().percent:.0f}% | top CPU: {cpu} | top RAM: {ram}")


def mode():
    try: return MODE.read_text().strip() or "auto"
    except OSError: return "auto"


def job_procs():
    """every process of a running background job (the job and all it started), with its job's entry"""
    try: reg = json.loads(REG.read_text(encoding="utf-8"))
    except (OSError, ValueError): return []
    out = []
    for n, j in reg.items():
        for pid in (j.get("child"), j.get("pid")):
            try:
                p = psutil.Process(pid); out += [(n, j, q) for q in [p, *p.children(recursive=True)]]
            except (psutil.Error, TypeError, ValueError):
                pass
    return out


def storm_guard(seen, births):
    now = time.time()
    for p in psutil.process_iter(["pid", "name", "create_time", "ppid"]):
        if p.pid in seen: continue
        seen.add(p.pid)
        name = (p.info["name"] or "").lower()
        if name in MANY_OK or not p.info["create_time"] or now - p.info["create_time"] > STORM_SECONDS: continue
        births[(name, p.info["ppid"])].append((p.info["create_time"], p.pid))   # a storm: one parent starting the same program again and again
    seen &= set(psutil.pids())
    for (name, parent), q in list(births.items()):
        if not q: births.pop((name, parent)); continue
        while q and now - q[0][0] > STORM_SECONDS: q.popleft()
        if len(q) >= STORM_NEW:
            stopped = 0
            for _, pid in list(q)[STORM_KEEP:]:
                try:
                    p = psutil.Process(pid)
                    for c in [*p.children(recursive=True), p]: c.kill()
                    stopped += 1
                except psutil.Error:
                    pass
            log(f"storm: {len(q)} new {name} in {STORM_SECONDS}s; stopped {stopped} newest (kept {STORM_KEEP})")
            notify(f"{name} was started {len(q)} times in {STORM_SECONDS} s: stopped the extra copies.")
            q.clear()


def safety(on, cores):
    """on: jobs off the reserved cores, at idle priority, newest heavy ones paused while RAM is over 90%"""
    keep = list(range(max(1, cores - RESERVE))) if on else list(range(cores))
    idle = psutil.IDLE_PRIORITY_CLASS if on else psutil.BELOW_NORMAL_PRIORITY_CLASS
    procs = job_procs()
    for _, _, p in procs:
        try:
            if p.cpu_affinity() != keep: p.cpu_affinity(keep)
            if p.nice() != idle: p.nice(idle)
        except psutil.Error:
            pass
    acted = set()   # one line per job and action, not one per process
    heavy = sorted({(j["started"], n) for n, j, _ in procs if j.get("low")})
    ram = psutil.virtual_memory().percent
    for k, (_, n) in enumerate(heavy):   # the oldest heavy job always runs
        pause = on and k > 0 and ram > 90
        for m, j, p in procs:
            if m != n: continue
            try:
                if pause and p.status() != psutil.STATUS_STOPPED: p.suspend(); acted.add(f"RAM {ram:.0f}%: paused job {n}")
                elif not pause and p.status() == psutil.STATUS_STOPPED and not j.get("paused"): p.resume(); acted.add(f"resumed job {n}")
            except psutil.Error:
                pass
    for a in sorted(acted): log(a)
    if acted: snapshot("  ")


def run():
    me = HOME / "watchdog.pid"
    try:
        if psutil.pid_exists(int(me.read_text())) and "watchdog" in " ".join(psutil.Process(int(me.read_text())).cmdline()): return
    except (OSError, ValueError, psutil.Error):
        pass
    me.write_text(str(os.getpid()))
    psutil.Process().nice(psutil.HIGH_PRIORITY_CLASS)   # it must still run when everything else is stuck
    cores, seen, births, on, load = psutil.cpu_count(), set(psutil.pids()), defaultdict(deque), False, deque(maxlen=15)
    log("watchdog started"); last = 0
    while True:
        try:
            storm_guard(seen, births)
            load.append(max(psutil.cpu_percent(), psutil.virtual_memory().percent))
            avg, m = sum(load) / len(load), mode()
            want = m == "on" or (m == "auto" and (avg > BUSY_ON or (on and avg > BUSY_OFF)))
            if want != on: log(f"safety mode {'on' if want else 'off'} (mode {m}, PC {avg:.0f}% busy)"); on = want; snapshot("  ")
            safety(on, cores)
            if time.time() - last >= (60 if avg >= 70 else 600): snapshot(); last = time.time()   # every minute while busy, else every 10
        except Exception as e:
            log(f"error: {e}")
        time.sleep(2)


def main(a):
    if a[:1] in (["on"], ["off"], ["auto"]):
        HOME.mkdir(parents=True, exist_ok=True); MODE.write_text(a[0]); print(f"safety mode: {a[0]}"); return
    if a[:1] == ["status"]:
        print(f"mode: {mode()}"); print("\n".join(LOG.read_text(encoding="utf-8").splitlines()[-10:]) if LOG.exists() else "(no log yet)"); return
    run()


if __name__ == "__main__":
    main(sys.argv[1:])

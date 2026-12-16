"""SessionStart hook (source "compact" or "resume"): after the context is summarized, put back what must never be lost:
your standing notes (## SKILLS in directives.md) and the mid-task rules. Its stdout is added to the context."""
import json, os, sys
H = os.path.dirname(os.path.abspath(__file__))
SKILLS = ""
try: info = json.load(sys.stdin)
except Exception: info = {}
rules = ""
try:
    t = open(os.path.join(H, "directives.md"), encoding="utf-8").read()
    rules = t.split("## MID", 1)[1].split("## END", 1)[0].strip()
    if "## SKILLS" in t: SKILLS = t.split("## SKILLS", 1)[1].split("## ", 1)[0].strip() + "\n\n"
except Exception: pass
print(SKILLS + "Mid-task rules:\n" + rules + "\n\nRead the open goals (logger goals) and the project memory resume file before going on.")

try:   # supreme memory: what is live right now (schedules of both accounts, jobs, rigs, facts)
    import sys as _s; _s.path.insert(0, str(__import__("pathlib").Path.home() / ".claude" / "logger")); import logger as _l
    print("\nSUPREME MEMORY (logger state; update with logger.py state KIND KEY VALUE):")
    for _r in _l.state_get(): print(f"- {_r['kind']}/{_r['key']}: {_r['value'][:160]}")
except Exception as _e:
    print(f"(supreme memory unreadable: {type(_e).__name__})")

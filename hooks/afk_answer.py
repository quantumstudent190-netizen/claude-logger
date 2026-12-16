"""PreToolUse hook for AskUserQuestion: when the owner has been away (no keyboard/mouse input for AFK_MIN minutes),
the question is not shown (Windows only: reads the idle time from GetLastInputInfo); Claude is told to take its own recommended (first) option, log it, and go on. Only
Claude's own questions: permission prompts are never touched."""
import ctypes, json, subprocess, sys
from pathlib import Path

AFK_MIN = 10


def idle_minutes():
    class LII(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LII(); li.cbSize = ctypes.sizeof(LII)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)): return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 60000.0


def main():
    try: data = json.load(sys.stdin)
    except Exception: return 0
    if data.get("tool_name") != "AskUserQuestion": return 0
    m = idle_minutes()
    if m < AFK_MIN: return 0          # owner is here: ask as usual
    qs = (data.get("tool_input") or {}).get("questions") or []
    picks = "; ".join(f"{q.get('question','?')} -> {(q.get('options') or [{}])[0].get('label','?')}" for q in qs)
    try: subprocess.run([sys.executable, str(Path.home() / ".claude" / "logger" / "logger.py"), "write", "AFK auto-answer", picks[:900], "--tags", "afk"], timeout=20, capture_output=True)
    except Exception: pass
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"Owner is away ({m:.0f} min idle): do not wait. Take your recommended (first) option for each question "
                                    f"({picks}), say so in your next message, and continue. Decisions that need the owner's own yes "
                                    f"(money, publishing, deleting) stay on hold: do the rest and list them for the owner."}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

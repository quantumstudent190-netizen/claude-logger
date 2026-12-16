"""PreToolUse hook (): everything Claude does serves a goal.
- Goals are per session (the session that set them); a session without one is never blocked.
- Anything that keeps running after the call (a background Bash, a Monitor, a subagent, a new session) must name the goal
  it serves in its description: "goal N" (N = an open goal of this session). Detached jobs: jobs.py run --goal N.
Free: the logger itself, questions to the owner, loading tools."""
import json, os, re, sqlite3, sys
H = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(os.path.dirname(H), "logger", "logger.db")
FREE = ("mcp__logger__", "AskUserQuestion", "ToolSearch", "TaskStop", "mcp__ccd_turn__", "SendUserFile")
PLAN = ("Plan first ({what} for this session). Every command must serve a goal AND a task. Before going on: "
        "1) set the goal with the owner's exact words + what done looks like (logger goal \"WORDS\" \"MEANING\"); "
        "2) write the COMPLETE task list from start to end (the end = the goal done), each step as a logger todo "
        "(logger.py state todo 'goal N/step-name' 'what; waits: JOB'), and the same list in the session's own plan "
        "(update_plan), so it survives compaction and account switches; 3) name 'goal N' in every background command. "
        "Then retry this call (it is allowed now; this reminder shows once).")
SPAWN = {"Monitor", "Agent", "mcp__ccd_session__start_session"}




def deny(why):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))


def main():
    try:
        ev = json.load(sys.stdin)
    except Exception:
        return
    tool, inp = ev.get("tool_name", ""), ev.get("tool_input") or {}
    if tool.startswith(FREE) or os.path.exists(os.path.join(H, "ALLOW_STOP")):
        return
    text = json.dumps(inp)
    if tool == "Bash" and re.search(r"logger(\.py)?\"?\s+goal|goal_set", text):
        return
    sid = str(ev.get("session_id", ""))
    try:
        with sqlite3.connect(DB) as c:   # session side (): only this session's own goals count
            ids = [r[0] for r in c.execute("SELECT id FROM goals WHERE done IS NULL AND session=?", (sid,)).fetchall()]
    except Exception:
        return
    try:
        with sqlite3.connect(DB) as c:
            tasks = [k for (k,) in c.execute("SELECT key FROM state WHERE kind='todo'").fetchall()
                     if k.split("/", 1)[0].replace("goal ", "").strip() in {str(i) for i in ids}]
    except Exception:
        tasks = []
    if not ids or not tasks:
        # every command serves a goal AND a task. Not forced: one reminder per session and
        # state (no goal / goal without tasks), then tools run (scheduled runs and other sessions are never trapped)
        flag = os.path.join(H, f"planned-{sid[:12]}-{'g' if ids else 'n'}")
        if not os.path.exists(flag):
            open(flag, "w").close()
            return deny(PLAN.format(what="no goal" if not ids else f"goal(s) {ids} but no tasks"))
        return
    if not ids:
        return
    spawn = tool in SPAWN or (tool == "Bash" and inp.get("run_in_background"))
    if spawn:
        said = " ".join(str(inp.get(k, "")) for k in ("description", "prompt", "title"))
        m = re.search(r"goal\s*#?(\d+)", said, re.I)
        if not m or int(m.group(1)) not in ids:
            return deny(f"This keeps running after the call: put the goal it serves in its description, e.g. 'goal {ids[-1]}: ...' "
                        f"(open goals here: {ids}).")


main()

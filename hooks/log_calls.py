"""PostToolUse hook: every tool call of every session goes to the logger (calls table): tool + a one-line summary.
Never blocks or fails a tool: any error here is swallowed."""
import json, sys
sys.path.insert(0, str(__import__("pathlib").Path.home() / ".claude" / "logger"))
try:
    import logger
    d = json.loads(sys.stdin.read() or "{}")
    t, i = d.get("tool_name", "?"), d.get("tool_input") or {}
    pick = i.get("description") or i.get("command") or i.get("file_path") or i.get("pattern") or i.get("query") or i.get("url") \
        or i.get("action") or i.get("prompt") or json.dumps(i, ensure_ascii=False)
    r = d.get("tool_response")
    bad = isinstance(r, dict) and (r.get("is_error") or r.get("isError") or r.get("interrupted"))
    if t == "mcp__logger__goal_set" or (t == "Bash" and "logger.py goal " in str(i.get("command", ""))):
        with logger.db() as c:   # a goal belongs to the session that set it (the hooks read this)
            c.execute("UPDATE goals SET session=? WHERE id=(SELECT MAX(id) FROM goals)", (d.get("session_id"),))
    logger.call_log(t, " ".join(str(pick).split())[:300], not bad, d.get("cwd"), d.get("session_id"))
except Exception:
    pass

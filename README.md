> **Moved:** this project is now part of [Claude+](https://github.com/quantumstudent190-netizen/claude-plus) (logger + account switcher in one tool). New work happens there.

# claude-logger

A shared notebook, to-do list and finish line for every Claude Code session on one computer. Plain Python, one SQLite
file, no dependencies. Made by the team behind [Dylem](https://dylem.pages.dev).

Claude forgets. Its context gets summarized, sessions end, you switch accounts. claude-logger keeps what matters outside
the context window, where every session (and every account) reads the same thing:

- **Goals** in your own words, plus what "done" means. A summary can never blur them.
- **To-dos** under each goal, each one marked with the job it waits on.
- **A final goal** per project folder: the finish line, kept after every smaller goal is done.
- **Notes, heartbeats, tasks and a clock**: who works where, on what, since when. Sessions never edit the same files.
- **Live state** (schedules, accounts, repos, facts) and **every tool call** every session made.
- **Detached jobs** (`jobs/jobs.py`): long commands keep running if Claude Code closes; Claude only watches them.

And hooks that keep Claude honest:

| hook | what it does |
|---|---|
| `keep_going.py` (Stop) | refuses to end a turn while a goal is open and nothing runs for it, while a to-do does not wait on a running job, while your last message is not on the list, or while the folder's final goal is open with no goal under it. A usage limit always lets it stop. |
| `goal_gate.py` (PreToolUse) | reminds Claude to set a goal and its full task list before working, and to name the goal of every background job. |
| `prompt_memory.py` (UserPromptSubmit) | marks each message so it must land on the to-do list; shows what the shared state holds. |
| `log_calls.py` (PostToolUse) | records every tool call. |
| `after_compact.py` (SessionStart) | after a summary, puts back your rules and the live state. |
| `afk_answer.py` (AskUserQuestion, Windows) | when you are away 10+ minutes, Claude takes its own recommended option and logs it; money, publishing and deleting stay on hold. |

Your rules live in `hooks/directives.md` (`## SKILLS`, `## MID`, `## END`): the hooks print them so Claude checks each one.

## Install

1. Copy `logger/`, `hooks/` and `jobs/` into `~/.claude/`.
2. Merge `settings.example.json` into `~/.claude/settings.json` (use full paths if `~` is not expanded on your system).
3. Edit `hooks/directives.md` with your own rules.

Escape hatches: create `~/.claude/hooks/ALLOW_STOP` to turn the stop gate off; `~/.claude/hooks/ASKED` lets one turn end for a real question.

## Use

Same functions, two doors: the `logger` MCP server (21 tools) and the command line.

```
python ~/.claude/logger/logger.py goal "the user's exact words" "what done looks like"
python ~/.claude/logger/logger.py state todo "goal 3/tests" "run the suite; waits: testjob"
python ~/.claude/logger/logger.py state final "C:/work/myapp" "1.0 shipped and announced"
python ~/.claude/logger/logger.py -h
```

Several Claude accounts on one PC share the same logger: `accounts`, `account-add EMAIL`, `account-del EMAIL`. The
logger never signs in or out; it only remembers which account hit its limit, so the next one picks up from the same list.

MIT licence.

## PC watchdog and the smart queue

`jobs/jobs.py run NAME --goal N --low` queues heavy jobs: one always runs, more start while CPU, RAM and GPU stay under 90%, and the newest pause when the PC gets busier (your own games count). `watchdog/watchdog.py` (start it hidden at logon) stops process storms and has a safety mode that keeps 2 cores free for you: `python watchdog.py on|off|auto|status`.

## Timers

A message for Claude at a PC-clock time or after a countdown, once or repeating:

    python logger/logger.py timer 09:00 "check the overnight jobs" --repeat weekdays
    python logger/logger.py timer 35m "look at the build"            # once
    python logger/logger.py timer 7PM "evening report" --repeat yes  # daily at 19:00
    python logger/logger.py timer 2h "stretch" --repeat yes          # every 2 hours
    python logger/logger.py timers / timer-del ID

`--repeat`: daily, weekly, monthly, yearly, weekdays, weekends, day names (`mon,fri`), `every 3 days`, `every 45m`.
Delivery: run `logger.py --session ID timer-watch` as a Claude Code Monitor (it prints the message and ends, which
wakes Claude); the prompt hook also lists due and upcoming timers. Timers only message Claude; they never run anything.
MCP tools: timer_set, timer_list, timer_del.

"""Accounts: any number of Claude accounts sharing one PC and one logger.

A plain list with each account's status: which one is signed in now, and whether its last usage limit is still
marked. The keep_going hook marks the signed-in account "limited" when a limit hits; working on it again clears the
mark. Nothing here signs in or out.

Kept in logger state, kind "account", key = the account's e-mail, value = JSON {"limited": unix time or null}.
Command line (through logger.py): accounts | account-add EMAIL | account-del EMAIL | limit-hit
"""
import json
import time


def _lg():
    import logger
    return logger


def _all():
    return {r["key"]: json.loads(r["value"] or "{}") for r in _lg().state_get("account") if "@" in r["key"]}


def _put(email, value):
    _lg().state_set("account", email, json.dumps(value))


def add(email):
    """add an account to the list (no secrets: only its e-mail)"""
    if email not in _all(): _put(email, {"limited": None})
    return listing()


def remove(email):
    _lg().state_del("account", email)
    return listing()


def listing():
    """every account: signed in now, and when its last usage limit hit (None once it works again)"""
    cur, out = _lg().account(), []
    for e, v in sorted(_all().items()):
        t = v.get("limited")
        out.append({"account": e, "active": e == cur,
                    "limit hit": time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else None})
    return out


def limit_hit():
    """the signed-in account reached its usage limit: mark it and log it (the work is already saved in the logger)"""
    lg = _lg()
    cur = lg.account()
    if not cur: return {"error": "no signed-in account found"}
    _put(cur, {"limited": time.time()})
    lg.log_write("usage limit", f"usage limit reached on {cur}; everything is saved", tags="accounts")
    return {"account": cur}


def working():
    """the signed-in account is working again: its limit mark is cleared"""
    cur = _lg().account()
    if cur and (_all().get(cur) or {}).get("limited"): _put(cur, {"limited": None})

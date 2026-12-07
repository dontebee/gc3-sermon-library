"""Read-only check of META_ACCESS_TOKEN: who it belongs to and what it may do.

Prints metadata only (rerun 2) (app, user type, scopes, validity, Page count). Never
prints the token. Talks to Meta and nothing else; writes nothing.
"""
import os
import sys
import requests

GRAPH = "https://graph.facebook.com/v21.0"
tok = os.environ.get("META_ACCESS_TOKEN", "").strip()
if not tok:
    print("META_ACCESS_TOKEN is not set.")
    sys.exit(0)


def get(path, **params):
    params["access_token"] = tok
    r = requests.get(f"{GRAPH}/{path}", params=params, timeout=60)
    try:
        return r.json()
    except ValueError:
        return {"error": {"message": f"HTTP {r.status_code}"}}


d = get("debug_token", input_token=tok).get("data", {})
print("valid:", d.get("is_valid"))
print("type:", d.get("type"))
print("app:", d.get("application"), d.get("app_id"))
exp = d.get("expires_at")
print("expires_at:", "never" if exp == 0 else exp)
print("scopes:", ", ".join(sorted(d.get("scopes", []))))
for g in d.get("granular_scopes", []):
    print("granular:", g.get("scope"), "targets:", len(g.get("target_ids", []) or []))
if d.get("error"):
    print("debug error:", d["error"].get("message"))

me = get("me", fields="id,name")
print("me:", me.get("name"), "| error:", (me.get("error") or {}).get("message"))

perms = get("me/permissions").get("data", [])
print("permissions:", ", ".join(f"{p.get('permission')}={p.get('status')}" for p in perms))

acc = get("me/accounts", fields="id,name", limit=100)
pages = acc.get("data", [])
print("pages visible:", len(pages), "|", ", ".join(p.get("name", "?") for p in pages))
if acc.get("error"):
    print("pages error:", acc["error"].get("message"))

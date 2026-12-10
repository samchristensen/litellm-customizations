#!/usr/bin/env python3
"""Apply access.json: grant pass-through route groups to keys/teams (metadata.allowed_passthrough_routes).

  ./apply_access.py           add missing grants (other metadata and extra routes are kept)
  ./apply_access.py --check   only report; exit 1 if anything is missing or inconsistent

Also checks that every auth: true pass-through path in config.yaml belongs to a route group, so a new
route can't be added without deciding who gets it. Uses LITELLM_MASTER_KEY from .env.
"""
import json, os, pathlib, re, sys, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
BASE = os.environ.get("LITELLM_URL", "http://localhost:4000")


def master_key():
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("LITELLM_MASTER_KEY="):
            return line.split("=", 1)[1].strip().strip('"\'')
    sys.exit("LITELLM_MASTER_KEY not in .env")


def api(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {MK}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def config_auth_paths():
    """auth: true pass-through paths declared in config.yaml (simple line scan, no YAML dependency)."""
    paths, current = [], None
    for line in (ROOT / "config.yaml").read_text().splitlines():
        m = re.match(r"\s*- path:\s*(\S+)", line)
        if m: current = m.group(1)
        elif current and re.match(r"\s*auth:\s*true", line): paths.append(current); current = None
    return paths


def main():
    check = "--check" in sys.argv
    spec = json.loads((ROOT / "access.json").read_text())
    groups = spec["route_groups"]
    problems = []
    grouped = {p for routes in groups.values() for p in routes}
    for p in config_auth_paths():
        if p not in grouped:
            problems.append(f"config.yaml route {p} is in no access.json route group")

    def wanted(names):
        missing = [n for n in names if n not in groups]
        if missing: problems.append(f"unknown route group(s): {missing}")
        return sorted({r for n in names if n in groups for r in groups[n]})

    keys, page = {}, 1
    while True:  # /key/list pages are at most 100
        r = api("GET", f"/key/list?return_full_object=true&size=100&page={page}")
        keys |= {k.get("key_alias"): k for k in r.get("keys", [])}
        if page >= (r.get("total_pages") or 1): break
        page += 1
    for alias, names in spec.get("keys", {}).items():
        k = keys.get(alias)
        if not k: problems.append(f"key {alias!r} not found"); continue
        meta = dict(k.get("metadata") or {})
        have = set(meta.get("allowed_passthrough_routes") or [])
        need = set(wanted(names)) - have
        if not need: print(f"ok      key  {alias}"); continue
        if check: problems.append(f"key {alias!r} missing {sorted(need)}"); continue
        meta["allowed_passthrough_routes"] = sorted(have | need)
        api("POST", "/key/update", {"key": k["token"], "metadata": meta})
        print(f"granted key  {alias}: {sorted(need)}")

    teams = spec.get("teams", {})
    if teams:
        tl = api("GET", "/team/list")
        tl = tl if isinstance(tl, list) else tl.get("teams", [])
        by_alias = {t.get("team_alias"): t for t in tl}
        for alias, names in teams.items():
            t = by_alias.get(alias)
            if not t: problems.append(f"team {alias!r} not found"); continue
            meta = dict(t.get("metadata") or {})
            have = set(meta.get("allowed_passthrough_routes") or [])
            need = set(wanted(names)) - have
            if not need: print(f"ok      team {alias}"); continue
            if check: problems.append(f"team {alias!r} missing {sorted(need)}"); continue
            meta["allowed_passthrough_routes"] = sorted(have | need)
            api("POST", "/team/update", {"team_id": t["team_id"], "metadata": meta})
            print(f"granted team {alias}: {sorted(need)}")

    for p in problems: print("PROBLEM", p)
    sys.exit(1 if problems else 0)


MK = master_key()
if __name__ == "__main__":
    main()

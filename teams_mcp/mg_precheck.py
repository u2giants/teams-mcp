#!/usr/bin/env python3
"""Read-only pre-check of proposed ColdLion merch-group (MG) changes against the live ColdLion API.

Run it on every row before it goes on Jamielynn's workbook. It writes nothing anywhere.

Input: a CSV with columns
  action      add | on | off | rename | item
  division    CW001 | SP001 | EH001
  mg_type     01..10 (two digits)
  category    mgCategory exactly as ColdLion shows it (Wall, Storage, Floor, ...); blank allowed
  code        the MG code (for item rows: the new code)
  name        the code's name (add/rename: the new name; on/off: optional)
  item        item number (item rows only)
  parent      the full 'MG01 > MG02' the code is requested for (required on MG03 add rows)

Optional second argument: DesignFlow's parent tree as a CSV. ColdLion holds no parents, so
without it every MG03 add whose name already exists is blocked. Export it fresh, read-only:
  select m."divisionCode_fk" division, m."mgTypeCode" mg_type, m."mgCategory" category, m.mg_code code,
         m.mg_desc name, concat(g.mg_code || ' ' || g.mg_desc || ' > ', p.mg_code || ' ' || p.mg_desc) parent,
         (select count(*) from dflow_prod."itemHeader" h
           where h.udf_merchgroup03_id = m.mg_id) items
    from dflow_prod."merchGroup" m join dflow_prod."merchGroup" p on p.mg_id = m.parent_id
    left join dflow_prod."merchGroup" g on g.mg_id = p.parent_id
   where m."mgTypeCode" in ('02', '03');
With it, a new MG03 may reuse a name only under a different MG01 > MG02 of the same division
(every MG value has one parent: owner ruling 2026-12-30). A same-name value that MG02 only borrows
does not count: its code also sits under another MG02 that has more items, all statuses ("items" column).

The API key comes from env K, injected by the 1Password op_run tool:
  env K = op://vibe_coding/Coldlion ERP API key x5.coldlion.com/credential
Never print it.

Exit code: 0 = no BLOCK rows, 1 = at least one BLOCK, 2 = could not read ColdLion.
"""
import csv
import json
import os
import re
import sys
import urllib.parse
import urllib.request

BASE = "http://x5.coldlion.com/EhpApi"
COMPANY = "EDGEHOME"
DIVISIONS = ("CW001", "SP001", "EH001")
STOP = {"with", "w", "and", "the", "of", "other", "plain", "print"}


def get(path, params):
    url = f"{BASE}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-API-Key": os.environ["K"]})
    with urllib.request.urlopen(req, timeout=120) as r:
        body = json.load(r)
    return body if isinstance(body, list) else body.get("content", [])


FILLER = {"w", "with", "and", "the", "of", "a"}


def norm(s):
    """Same-name key: ignores case, punctuation, word order and filler words ('w/', 'with', 'and')."""
    return " ".join(sorted(w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in FILLER))


def words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2 and w not in STOP}


def active_mark(value):
    """ColdLion's active mark as Y or N. A blank mark means active (owner ruling 2026-11-03,
    popcre/designflow-data-syncing docs/coldlion-merch-group-sync.md)."""
    return (value or "").strip().upper() or "Y"


def has_parent(value):
    """True for a full 'MG01 > MG02' parent: exactly two parts, neither blank."""
    parts = [p.strip() for p in (value or "").split(">")]
    return len(parts) == 2 and all(parts)


def names(text, code, name):
    """True when text is the code, the name, or 'code name'."""
    return norm(text) in {norm(code), norm(name), norm(f"{code} {name}")}


def is_borrowed(child, here):
    """True when the MG03's code also sits under another MG02 with more items: that one is its main parent."""
    def items(t):
        return int(t.get("items") or 0)

    return any(items(t) > items(child) for t in here if t["mg_type"] == "03" and t["code"] == child["code"]
               and t["category"] == child["category"] and norm(t["parent"]) != norm(child["parent"]))


def reuse_problem(row, same_name, tree):
    """(why a new MG03 may not reuse an existing name, or None; the borrowed codes it replaces)."""
    if tree is None:
        return "pass the DesignFlow tree CSV to prove it belongs to a different parent", []
    div, cat = row["division"].strip(), (row.get("category") or "").strip()
    mg01, mg02 = [p.strip() for p in row["parent"].split(">")]
    here = [t for t in tree if t["division"] == div]
    homes = [t for t in here if t["mg_type"] == "02" and t["category"] == cat
             and names(mg02, t["code"], t["name"]) and norm(mg01) == norm(t["parent"])]
    if len(homes) != 1:
        return f"parent '{row['parent'].strip()}' matches {len(homes)} MG02 in the tree: write it as 'code name > code name'", []
    home = homes[0]
    children = [t for t in here if t["mg_type"] == "03" and t["category"] == cat
                and norm(t["parent"]) == norm(f"{home['parent']} > {home['code']} {home['name']}")]
    twins = [t for t in children if norm(t["name"]) == norm(row["name"])]
    own = [t["code"] for t in twins if not is_borrowed(t, here)]
    if own:
        return f"that parent already has its own value with this name ({', '.join(own)})", []
    for c in same_name:
        if c["cat"] == cat and not any(t["mg_type"] == "03" and t["code"] == c["code"] and t["category"] == c["cat"] for t in here):
            return f"code {c['code']} has no parent in DesignFlow yet: place that one, don't add another", []
    return None, sorted({t["code"] for t in twins})


def load_tree(path):
    with open(path, encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def load_codes(types):
    rows = []
    for d in DIVISIONS:
        for t in sorted(types):
            # No "active" parameter: filtering by Y and N never returns the codes whose mark is blank.
            for x in get("merchGroupDetails", {"companyCode": COMPANY, "mgTypeCode": t, "divisionCode": d}):
                rows.append({"div": d, "type": t, "code": (x.get("mgCode") or "").strip(),
                             "name": (x.get("mgDesc") or "").strip(), "cat": (x.get("mgCategory") or "").strip(),
                             "active": active_mark(x.get("active"))})
    return rows


def check(row, codes, tree=None):
    a = row["action"].strip().lower()
    div, t, cat = row["division"].strip(), row["mg_type"].strip().zfill(2), row.get("category", "").strip()
    code, name = row["code"].strip(), row.get("name", "").strip()
    out = []
    same_div_type = [c for c in codes if c["div"] == div and c["type"] == t]
    exact = [c for c in same_div_type if c["code"] == code and c["cat"] == cat]

    def flag(level, msg):
        out.append((level, msg))

    if a == "item":
        item = row["item"].strip()
        found = [x for x in get("items", {"itemNo": item, "companyCode": COMPANY, "size": 50}) if (x.get("itemNo") or "").strip() == item]
        if len(found) != 1:
            flag("BLOCK", f"ColdLion returns {len(found)} EDGEHOME rows for item {item}")
            return out
        cur = found[0]
        field = f"merchGroup{t}"
        flag("INFO", f"item now: division {cur.get('divisionCode')} active {cur.get('active')} MG01 {cur.get('merchGroup01')} MG02 {cur.get('merchGroup02')} MG03 {cur.get('merchGroup03')} {field}={cur.get(field)}")
        if (cur.get(field) or "").strip() == code:
            flag("DONE", f"{field} is already {code}: drop this row")
        target = [c for c in codes if c["div"] == cur.get("divisionCode") and c["type"] == t and c["code"] == code]
        if not [c for c in target if c["active"] == "Y"]:
            flag("BLOCK", f"{code} is not an active MG{t} code in {cur.get('divisionCode')}")
        return out

    if a == "add":
        if t == "03" and not has_parent(row.get("parent")):
            flag("BLOCK", "no parent: fill the parent column with the full 'MG01 > MG02' this MG03 is requested for")
        if exact:
            e = exact[0]
            flag("DONE" if norm(e["name"]) == norm(name) and e["active"] == "Y" else "BLOCK",
                 f"{div} MG{t} {code} already exists in '{cat}' as '{e['name']}' (active {e['active']})")
        same_name = [c for c in same_div_type if norm(c["name"]) == norm(name) and c["code"] != code]
        reuse = t == "03" and same_name and has_parent(row.get("parent"))
        problem, replaces = reuse_problem(row, same_name, tree) if reuse else ("use it, don't add a duplicate", [])
        for shared in replaces:
            flag("INFO", f"replaces the shared code {shared}, whose main parent is another MG02")
        for c in same_name:
            flag("BLOCK" if problem else "INFO",
                 f"same name already exists as code {c['code']} (category '{c['cat'] or 'blank'}', active {c['active']}): "
                 + (problem or "allowed, it belongs to a different parent"))
        other_cat = [c for c in same_div_type if c["code"] == code and c["cat"] != cat]
        for c in other_cat:
            flag("INFO", f"{code} also means '{c['name']}' in category '{c['cat'] or 'blank'}' (allowed: codes are scoped by category)")
    elif a in ("on", "off"):
        if not exact:
            flag("BLOCK", f"no {div} MG{t} {code} row in category '{cat}' exists")
        else:
            e = exact[0]
            want = "Y" if a == "on" else "N"
            if e["active"] == want:
                flag("DONE", f"already Active = {want}")
            if a == "on":
                for c in same_div_type:
                    if c["code"] != code and c["active"] == "Y" and c["cat"] == cat and norm(c["name"]) == norm(e["name"]):
                        flag("BLOCK", f"active duplicate {c['code']} '{c['name']}' exists: move items there instead of switching {code} on")
                name = name or e["name"]
            else:
                flag("CHECK", "count items using this code in ColdLion and dflow_prod (all statuses) before switching it off; 0 is required")
    elif a == "rename":
        if not exact:
            flag("BLOCK", f"no {div} MG{t} {code} row in category '{cat}' exists")
        elif norm(exact[0]["name"]) == norm(name):
            flag("DONE", "already has that name")
        for c in same_div_type:
            if c["code"] != code and c["cat"] == cat and norm(c["name"]) == norm(name):
                flag("BLOCK", f"code {c['code']} already has the name '{name}' in '{cat}'")
    else:
        flag("BLOCK", f"unknown action '{a}'")

    if name and a in ("add", "on", "rename"):
        w = words(name)
        for c in same_div_type:
            if c["code"] == code or not w:
                continue
            overlap = w & words(c["name"])
            if overlap and norm(c["name"]) != norm(name) and (c["cat"] in (cat, "")):
                flag("WARN", f"similar: {c['code']} '{c['name']}' (category '{c['cat'] or 'blank'}', active {c['active']}) - confirm it is not the same thing")
    return out


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: mg_precheck.py proposals.csv [designflow_tree.csv]")
    rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8-sig")))
    tree = load_tree(sys.argv[2]) if len(sys.argv) == 3 else None
    try:
        codes = load_codes({r["mg_type"].strip().zfill(2) for r in rows})
    except Exception as e:  # noqa: BLE001
        print(f"could not read ColdLion: {type(e).__name__}")
        sys.exit(2)
    blocked = False
    for i, r in enumerate(rows, 1):
        label = f"{i}. {r['action']} {r['division']} MG{r['mg_type']} {r.get('category','')} {r['code']} {r.get('name','')} {r.get('item','')}".strip()
        res = check(r, codes, tree)
        verdict = "BLOCK" if any(l == "BLOCK" for l, _ in res) else "DONE" if any(l == "DONE" for l, _ in res) else "OK"
        blocked |= verdict == "BLOCK"
        print(f"[{verdict}] {label}")
        for level, msg in res:
            print(f"    {level}: {msg}")
    sys.exit(1 if blocked else 0)


if __name__ == "__main__":
    main()

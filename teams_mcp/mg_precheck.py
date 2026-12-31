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
  parent      the full parent the code is requested for: 'MG01' on an MG02 add, 'MG01 > MG02' on an MG03 add,
              each as 'code name' (required on both). Optional on on/rename rows: the tree gives the parent
  split       optional, MG02 and MG03 adds only: 'CODE stays with PARENT', e.g. 'C1 stays with N Soft storage'.
              Says that CODE is linked to two parents and is being split: it stays with PARENT, and this new
              value replaces it under this row's own parent. The checker proves both links in the tree and
              prints the split; the decision itself belongs to the work issue.

Optional second argument: DesignFlow's parent tree as a CSV. ColdLion holds no parents, so
without it every MG02 or MG03 add whose name already exists is blocked. Export it fresh, read-only:
  select m."divisionCode_fk" division, m."mgTypeCode" mg_type, m."mgCategory" category, m.mg_code code,
         m.mg_desc name, concat(g.mg_code || ' ' || g.mg_desc || ' > ', p.mg_code || ' ' || p.mg_desc) parent,
         coalesce(i.n, 0) items
    from dflow_prod."merchGroup" m join dflow_prod."merchGroup" p on p.mg_id = m.parent_id
    left join dflow_prod."merchGroup" g on g.mg_id = p.parent_id
    left join (select mg_id, count(*) n from (select udf_merchgroup02_id mg_id from dflow_prod."itemHeader"
                 union all select udf_merchgroup03_id from dflow_prod."itemHeader") u group by mg_id) i on i.mg_id = m.mg_id
   where m."mgTypeCode" in ('02', '03');
With it, a new MG02 may reuse a name only under a different MG01, and a new MG03 only under a different
MG01 > MG02, of the same division (the code is the value, the name is a label: owner rulings 2026-12-30 and
2026-12-31). A same-name value that the parent only borrows does not count: its code also sits under another
parent that has more items, all statuses ("items" column), or the split column says that it stays there.
Switching on and renaming an MG02 or MG03 follow the same rule, under every parent the code has in the tree.
When a same-name value exists and a parent is unknown, the row blocks.

An item row is checked in the category of the item's MG01, or of the new MG01 when the same list changes it.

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


def row_key(row):
    """(division, type, category) of a proposed row."""
    return row["division"].strip(), row["mg_type"].strip().zfill(2), (row.get("category") or "").strip()


def has_parent(value, mg_type):
    """True for a full parent: 'MG01' for an MG02, 'MG01 > MG02' for an MG03, no part blank."""
    parts = [p.strip() for p in (value or "").split(">")]
    return len(parts) == int(mg_type) - 1 and all(parts)


def names(text, code, name):
    """True when text is the code, the name, or 'code name'."""
    return norm(text) in {norm(code), norm(name), norm(f"{code} {name}")}


def is_borrowed(child, here):
    """True when the code also sits under another parent with more items: that one is its main parent."""
    items = {}  # per parent: the tree holds a few links twice, with the items divided over both rows
    for t in here:
        if (t["mg_type"], t["code"], t["category"]) == (child["mg_type"], child["code"], child["category"]):
            items[norm(t["parent"])] = items.get(norm(t["parent"]), 0) + int(t.get("items") or 0)
    return max(items.values()) > items[norm(child["parent"])]


def find_parent(row, codes, tree, rows):
    """(the parent an MG02 or MG03 add names, written in full, or None; why it was not found)."""
    div, t, cat = row_key(row)
    text = row["parent"].strip()
    here = [n for n in tree if n["division"] == div and n["mg_type"] == "02" and n["category"] == cat]
    if t == "02":
        mg01s = [n["parent"] for n in here] + [f"{c['code']} {c['name']}" for c in codes
                                               if c["div"] == div and c["type"] == "01" and c["cat"] == cat]
        found = next((m for m in mg01s if norm(m) == norm(text)), None)
        return found, None if found else f"parent '{text}' is not an MG01 of {div} '{cat}': write it as 'code name'"
    mg01, mg02 = [p.strip() for p in text.split(">")]
    homes = [n for n in here if names(mg02, n["code"], n["name"]) and norm(mg01) == norm(n["parent"])]
    if len(homes) == 1:
        return f"{homes[0]['parent']} > {homes[0]['code']} {homes[0]['name']}", None
    if not homes and any(r["action"].strip().lower() == "add" and row_key(r) == (div, "02", cat)
                         and norm(r.get("parent")) == norm(mg01) and names(mg02, r["code"].strip(), r.get("name")) for r in rows):
        return None, f"waits for its parent: MG02 '{mg02}' is requested in this list and is not in DesignFlow yet"
    return None, f"parent '{text}' matches {len(homes)} MG02 in the tree: write it as 'code name > code name'"


def read_split(row):
    """(code, the parent it stays with) from the split column; (None, None) when blank or unreadable."""
    found = re.fullmatch(r"(\S+) stays with (\S.*)", (row.get("split") or "").strip())
    return found.groups() if found else (None, None)


def reuse_problem(row, parent, same_name, tree, rows):
    """(why a new MG02 or MG03 may not reuse an existing name, or None; the shared codes it replaces)."""
    div, t, cat = row_key(row)
    here = [n for n in tree if n["division"] == div and n["mg_type"] == t]
    # A value with a blank category still belongs to its parent: ColdLion has a few MG03 codes like that.
    twins = [n for n in here if n["category"] in (cat, "") and norm(n["parent"]) == norm(parent)
             and norm(n["name"]) == norm(row["name"])]
    shared = {n["code"] for n in twins}
    split, keeper = read_split(row)
    if (row.get("split") or "").strip():
        if not split:
            return "cannot read the split column: write 'CODE stays with PARENT'", []
        if split not in shared:
            return f"split: code {split} is not a value named '{row['name'].strip()}' under '{parent}'", []
        if norm(keeper) == norm(parent) or not any(n["code"] == split and n["category"] in (cat, "")
                                                   and norm(n["parent"]) == norm(keeper) for n in here):
            return f"split: code {split} is not linked to another parent '{keeper}' in the tree", []
    own = sorted({n["code"] for n in twins if n["code"] != split and not is_borrowed(n, here)})
    if own:
        return f"that parent already has its own value with this name ({', '.join(own)})", []
    for r in rows:
        other, stays = read_split(r)
        if r["action"].strip().lower() == "add" and other in shared and row_key(r) == (div, t, cat) and norm(stays) == norm(parent):
            return f"another row in this list says code {other} stays with this parent", []
    for c in same_name:
        if c["cat"] in (cat, "") and not any(n["code"] == c["code"] and n["category"] == c["cat"] for n in here):
            return f"code {c['code']} has no parent in DesignFlow yet: place that one, don't add another", []
    return None, sorted(shared)


def check_add(row, codes, tree, rows, same_div_type, exact, flag):
    div, t, cat = row_key(row)
    code, name = row["code"].strip(), (row.get("name") or "").strip()
    same_name = [c for c in same_div_type if norm(c["name"]) == norm(name) and c["code"] != code]
    has_split = bool((row.get("split") or "").strip())
    homes = [n["parent"] for n in tree or [] if (n["division"], n["mg_type"], n["category"], n["code"]) == (div, t, cat, code)]
    exists = bool(exact) and norm(exact[0]["name"]) == norm(name) and exact[0]["active"] == "Y"
    parent, problem, replaces = None, None, []
    if t not in ("02", "03"):
        problem = "the split column is only for MG02 and MG03 adds" if has_split else None
    elif not has_parent(row.get("parent"), t):
        full = "'MG01 > MG02'" if t == "03" else "'MG01'"
        problem = f"no parent: fill the parent column with the full {full} this MG{t} is requested for"
    elif tree is None:
        if same_name or has_split:
            problem = "same name or split: pass the DesignFlow tree CSV to prove it belongs to a different parent"
    else:
        parent, problem = find_parent(row, codes, tree, rows)
        if parent and homes and norm(parent) not in {norm(h) for h in homes}:
            exists = False  # the code belongs to another parent, whatever its name
        if parent and not exists:
            problem, replaces = reuse_problem(row, parent, same_name, tree, rows)
    if problem:
        flag("BLOCK", problem)
    for r in rows:
        if r is not row and r["action"].strip().lower() == "add" and row_key(r) == (div, t, cat):
            if code and r["code"].strip() == code:
                flag("BLOCK", f"code {code} is asked for twice in this list")
            elif parent and norm(r.get("parent")) == norm(row["parent"]) and norm(r.get("name")) == norm(name):
                flag("BLOCK", f"this list asks for the same name under the same parent twice ({code} and {r['code'].strip()})")
    if exact:
        flag("DONE" if exists and not problem else "BLOCK",
             f"{div} MG{t} {code} already exists in '{cat}' as '{exact[0]['name']}' (active {exact[0]['active']})"
             + (f" under {', '.join(homes)}" if homes else ""))
    split, keeper = read_split(row)
    for shared in replaces:
        if shared == split:
            flag("SPLIT", f"declared: code {split} is linked to more than one parent. It stays with '{keeper}', and "
                 f"{code or 'this new value'} replaces it under '{parent}'. Confirm this decision on the work issue")
        else:
            flag("INFO", f"replaces the shared code {shared}, whose main parent is another one")
    for c in same_name:
        verdict = ("use it, don't add a duplicate" if t not in ("02", "03") else "see the BLOCK" if problem
                   else "allowed, it is not this parent's own value")
        flag("INFO" if t in ("02", "03") else "BLOCK",
             f"same name already exists as code {c['code']} (category '{c['cat'] or 'blank'}', active {c['active']}): {verdict}")
    for c in same_div_type:
        if c["code"] == code and c["cat"] != cat:
            flag("INFO", f"{code} also means '{c['name']}' in category '{c['cat'] or 'blank'}' (allowed: codes are scoped by category)")


def check_same_name(row, codes, tree, rows, same_name, flag):
    """An MG02 or MG03 being switched on or renamed may share its name only with values of other parents."""
    div, t, cat = row_key(row)
    code = row["code"].strip()

    def links(c, category):
        return [n for n in tree if (n["division"], n["mg_type"], n["category"], n["code"]) == (div, t, category, c)
                and has_parent(n["parent"], t)]

    listed = ", ".join(sorted(c["code"] for c in same_name))
    if tree is None:
        flag("BLOCK", f"same name as {listed}: pass the DesignFlow tree CSV to prove they belong to different parents")
        return
    parents = [n["parent"] for n in links(code, cat)]
    if (row.get("parent") or "").strip():
        if not has_parent(row["parent"], t):
            named, problem = None, f"parent '{row['parent'].strip()}' is not a full {'MG01 > MG02' if t == '03' else 'MG01'}"
        else:
            named, problem = find_parent(row, codes, tree, rows)
        if named and parents and norm(named) not in {norm(p) for p in parents}:
            problem = f"the row names parent '{named}', but {code} is under {', '.join(parents)}"
        if problem:
            flag("BLOCK", f"same name as {listed}, and the parent cannot be established: {problem}")
            return
        parents = parents or [named]
    if not parents:
        flag("BLOCK", f"same name as {listed}, and the parent cannot be established: {code} has no full parent "
             "in DesignFlow. Fill the parent column")
        return
    here = [n for n in tree if n["division"] == div and n["mg_type"] == t]
    for c in same_name:
        label = f"code {c['code']} '{c['name']}' (category '{c['cat'] or 'blank'}', active {c['active']})"
        theirs = links(c["code"], c["cat"])
        shared = [n for n in theirs if norm(n["parent"]) in {norm(p) for p in parents}]
        own = [n["parent"] for n in shared if not is_borrowed(n, here)]
        if not theirs:
            flag("BLOCK", f"same name as {label}, whose own parent cannot be established: it has no full parent in DesignFlow")
        elif own:
            flag("BLOCK", f"duplicate under the same parent '{own[0]}': {label}. Move items to one of them instead")
        elif shared:
            flag("INFO", f"same name as {label}: allowed, '{shared[0]['parent']}' only borrows it from its main parent")
        else:
            flag("INFO", f"same name as {label}: allowed, it is under another parent ({', '.join(n['parent'] for n in theirs)})")


def item_category(item, cur, codes, rows):
    """(the category of the item's MG01, that MG01). An MG01 change for the item in the same list counts."""
    mg01 = (cur.get("merchGroup01") or "").strip()
    for r in rows:
        if r["action"].strip().lower() == "item" and row_key(r)[1] == "01" and (r.get("item") or "").strip() == item:
            mg01 = r["code"].strip()
    found = [c["cat"] for c in codes if c["div"] == cur.get("divisionCode") and c["type"] == "01" and c["code"] == mg01]
    return (found[0] if found else None), mg01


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


def check(row, codes, tree=None, rows=()):
    """The findings on one row. rows is the whole list: a row can depend on a parent or an MG01 change in it."""
    a = row["action"].strip().lower()
    div, t, cat = row["division"].strip(), row["mg_type"].strip().zfill(2), row.get("category", "").strip()
    code, name = row["code"].strip(), row.get("name", "").strip()
    out = []
    same_div_type = [c for c in codes if c["div"] == div and c["type"] == t]
    exact = [c for c in same_div_type if c["code"] == code and c["cat"] == cat]

    def flag(level, msg):
        out.append((level, msg))

    if a != "add" and (row.get("split") or "").strip():
        flag("BLOCK", "the split column is only for MG02 and MG03 adds")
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
        target = [c for c in codes if c["div"] == cur.get("divisionCode") and c["type"] == t and c["code"] == code and c["active"] == "Y"]
        item_cat, mg01 = item_category(item, cur, codes, rows)
        if not target:
            flag("BLOCK", f"{code} is not an active MG{t} code in {cur.get('divisionCode')}")
        elif t != "01" and not any(c["cat"] in ("", item_cat) for c in target):
            flag("BLOCK", f"MG{t} {code} exists only as " + ", ".join(f"'{c['name']}' in {c['cat']}" for c in target)
                 + (f", and this item is {item_cat} (MG01 {mg01})" if item_cat else
                    f", and MG01 '{mg01}' is not a ColdLion code, so the item has no category: correct its MG01 first"))
        if t != "01" and cat and item_cat and cat != item_cat:
            flag("WARN", f"the row says category '{cat}', but the item is {item_cat} (MG01 {mg01})")
        return out

    if a == "add":
        check_add(row, codes, tree, rows, same_div_type, exact, flag)
    elif a in ("on", "off"):
        if not exact:
            flag("BLOCK", f"no {div} MG{t} {code} row in category '{cat}' exists")
        else:
            e = exact[0]
            want = "Y" if a == "on" else "N"
            if e["active"] == want:
                flag("DONE", f"already Active = {want}")
            if a == "on" and t in ("02", "03"):
                same_name = [c for c in same_div_type if c["code"] != code and c["active"] == "Y" and c["cat"] in (cat, "")
                             and norm(c["name"]) == norm(e["name"])]
                if same_name:
                    check_same_name(row, codes, tree, rows, same_name, flag)
                name = name or e["name"]
            elif a == "on":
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
        same_name = [c for c in same_div_type if c["code"] != code and norm(c["name"]) == norm(name)
                     and (c["cat"] == cat or c["cat"] == "" and t in ("02", "03"))]
        if same_name and t in ("02", "03"):
            if exact:
                check_same_name(row, codes, tree, rows, same_name, flag)
        else:
            for c in same_name:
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
        codes = load_codes({"01"} | {r["mg_type"].strip().zfill(2) for r in rows})  # MG01 gives the category
    except Exception as e:  # noqa: BLE001
        print(f"could not read ColdLion: {type(e).__name__}")
        sys.exit(2)
    blocked = False
    for i, r in enumerate(rows, 1):
        label = f"{i}. {r['action']} {r['division']} MG{r['mg_type']} {r.get('category','')} {r['code']} {r.get('name','')} {r.get('item','')}".strip()
        res = check(r, codes, tree, rows)
        verdict = "BLOCK" if any(l == "BLOCK" for l, _ in res) else "DONE" if any(l == "DONE" for l, _ in res) else "OK"
        blocked |= verdict == "BLOCK"
        print(f"[{verdict}] {label}")
        for level, msg in res:
            print(f"    {level}: {msg}")
    sys.exit(1 if blocked else 0)


if __name__ == "__main__":
    main()

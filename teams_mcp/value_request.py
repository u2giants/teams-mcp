"""Checks a message that asks Carlos to request new merchandise values. server.py sends it only when nothing stops it.

Owner decision, Albert Hazan, 2026-12-31 (Questions for Albert Q244): an automatic checker, not a person, releases
these messages. The session that writes one can only hand it in: the facts are read here, and the text that was
checked is the text that is sent. Nothing is stored as an approval, so there is none to reuse, change or expire.

Each value stands on a line of its own, in exactly this form (an MG02 names only its MG01):
  Please request Cork as a new MG03 under J Object > F4 Figural (EH001, Tabletop).
Everything else in the message may explain, and may not ask for any change.

Rules: popcre/shared-db docs/business-rules/merchandise-and-product-taxonomy.md ("What each division produces",
"mgCategory", "MG02 -> MG03 parent-child tree"). Only Carlos requests new codes: popcre/ai-devops
skills/shared/coldlion-mg-changes/SKILL.md. mg_precheck.py is an exact copy of that skill's script.
"""

from __future__ import annotations

import os
import re
import unicodedata

from teams_mcp import mg_precheck as mg

ALBERT, CLAUDE = "Albert Hazan", "Albert's Claude"
FORM = "Please request NAME as a new MG03 under MG01 > MG02 (DIVISION, CATEGORY)."
CATEGORIES = {
    "Wall": {"A": "Stretched/Box", "B": "Framed", "C": "Plaque", "D": "Functional", "E": "Other Wall"},
    "Tabletop": {"F": "Block", "G": "Box", "H": "Photo Frames", "J": "Object", "K": "Other Tabletop"},
    "Clock": {"M": "Clocks"},
    "Storage": {"N": "Soft Storage", "P": "Hard Storage", "R": "Other storage", "Q": "TBD storage"},
    "Workspace": {"S": "Stationery org", "T": "Desk Acc", "U": "Other workspace"},
    "Floor": {"V": "Floor coverings"},
    "Garden": {"W": "Garden"},
}
MADE = {"CW001": {"Wall", "Tabletop", "Clock"}, "SP001": {"Storage", "Workspace", "Floor", "Garden"},
        "EH001": set(CATEGORIES)}
# Codes linked to two parents whose split is decided on a work issue: (division, type, category, name) -> which parent
# keeps the code. Only the other parent may get a new value. The live links are proved on every request. A message
# cannot declare a split: add one here, with its record. DesignFlow's list has no item counts for MG02 (ai-devops#4322).
SPLITS = {
    # popcre/designflow-data-syncing#118, comment 8261007386, December 31, 2026: working choice, not an owner ruling.
    ("SP001", "02", "Storage", "chest"): "C1 stays with N Soft storage",
}
LINE = re.compile(r"(?:- |\d{1,2}\. )?Please request (?P<name>[A-Za-z0-9][\w /&'\"+.-]{0,39}?) as a new MG(?P<mg_type>0[23])"
                  rf" under (?P<parent>[^()>]{{3,60}}(?: > [^()>]{{3,60}}(?:\([^()>]{{1,30}}\))?)?) \((?P<division>{'|'.join(MADE)}),"
                  rf" (?P<category>{'|'.join(CATEGORIES)})\)\.")
# Any of these outside the request lines could be a request that nothing here has checked.
OTHER = re.compile(r"(?i)[|<>]|\b(?:CW001|SP001|EH001|EP001|MG[\s-]*\w*\d|coldlion"
                   r"|(?:request|creat|add|submit|enter|fil(?:e|ing)|rais(?:e|ing)|set\s?up|renam|remov|delet|retir|disabl|enabl"
                   r"|(?:de)?activat|assign|mov(?:e|ing)|chang|switch|turn|replac|merg|re-?cod|re-?assign|updat|insert|import"
                   r"|open|mak(?:e|ing)|includ|introduc|regist)\w*"
                   r"|also|as\s+well|likewise|ditto|the\s+same|another|new)\b|\btoo\s*(?:$|[.!?,;\n])")


def tree() -> list[dict]:
    """DesignFlow's MG02 and MG03 values with their parents, read now with a login that can read only this list."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(os.environ["VALUE_TREE_DSN"], connect_timeout=10, prepare_threshold=None, row_factory=dict_row) as db:
        rows = db.execute("select division, mg_type, category, code, name, parent, items from api.merch_value_tree()").fetchall()
    return [{key: str("" if value is None else value).strip() for key, value in row.items()} for row in rows]


def codes(types: set[str]) -> list[dict]:
    """ColdLion's live values of these types."""
    os.environ["K"] = os.environ["COLDLION_API_KEY"]  # the name that mg_precheck.py reads
    return mg.load_codes(types)


def facts(types: set[str]) -> tuple[list[dict], list[dict]]:
    return codes(types | {"02"}), tree()  # MG02 always: a parent must be switched on


def read(text: str) -> tuple[list[dict], str]:
    """The values the message asks for, and the rest of the message."""
    rows, rest = [], []
    for line in text.splitlines():
        found = LINE.fullmatch(line.strip())
        if found:
            rows.append({**found.groupdict(), "action": "add", "code": ""})
        else:
            rest.append(line)
    return rows, "\n".join(rest)


def form_stops(text: str, chat: dict | None) -> list[str]:
    """What stops the message before any fact is read."""
    stops = []
    title, members = ((chat or {}).get("topic") or "").split("+"), [m.get("displayName") for m in (chat or {}).get("members", [])]
    if not (chat and chat.get("chatType") == "group" and title[-2:] == ["Claude", "Albert"] and "Carlos" in title[:-2]
            and members.count(ALBERT) == 1 and members.count(CLAUDE) == 1
            and any((name or "").split()[:1] == ["Carlos"] for name in members)):
        stops.append("this is not the shared group with Carlos, Albert and Albert's Claude")
    if len(text) > 8000 or unicodedata.normalize("NFKC", text) != text or any(
            unicodedata.category(char) in {"Cf", "Co", "Cn"} or (unicodedata.category(char) == "Cc" and char not in "\r\n")
            for char in text):
        stops.append("the text is too long or holds characters that cannot be checked")
    rows, rest = read(text)
    if not rows:
        stops.append(f"no value is asked for. Write each one on its own line: {FORM}")
    if other := OTHER.search(rest):
        stops.append(f"outside the request lines the message may only explain, and '{other[0]}' could ask for something else")
    keys = [(row["division"], row["category"], mg.norm(row["parent"]), mg.norm(row["name"])) for row in rows]
    if len(set(keys)) != len(keys):
        stops.append("the same value is asked for twice")
    return stops


def value_stops(row: dict, live: list[dict], places: list[dict]) -> tuple[list[str], list[str]]:
    """What stops one value, and what is worth knowing about it."""
    division, category, kind = row["division"], row["category"], row["mg_type"]
    parent = [part.strip() for part in row["parent"].split(">")]
    if len(parent) != int(kind) - 1:
        return [f"MG{kind} needs {'MG01 > MG02' if kind == '03' else 'only its MG01'} as its parent"], []
    stops, notes = [], []
    first = re.fullmatch(r"([A-Z])\s+(.+)", parent[0])
    if not first or CATEGORIES[category].get(first[1], "").lower() != first[2].lower():
        stops.append(f"'{parent[0]}' is not an MG01 of {category}")
    if category not in MADE[division]:
        stops.append(f"{division} does not make {category} products")
    if kind == "03":
        homes = [node for node in places if node["division"] == division and node["category"] == category
                 and node["mg_type"] == "02" and mg.norm(node["parent"]) == mg.norm(parent[0])
                 and mg.norm(f"{node['code']} {node['name']}") == mg.norm(parent[1])]
        if len(homes) != 1:
            stops.append(f"DesignFlow does not have exactly one MG02 '{parent[1]}' there")
        elif [code["active"] for code in live if (code["div"], code["type"], code["cat"], code["code"])
              == (division, "02", category, homes[0]["code"])] != ["Y"]:
            stops.append(f"MG02 '{parent[1]}' is not switched on in ColdLion")
        for node in places:
            if (node["division"], node["category"], node["mg_type"]) == (division, category, "03") and " > " not in node["parent"] \
                    and mg.norm(node["name"]) == mg.norm(row["name"]):
                stops.append(f"code {node['code']} has this name and no full parent in DesignFlow: place that one first")
    if not any(code["div"] == division and code["type"] == kind for code in live):
        stops.append(f"ColdLion gave no MG{kind} for {division}, so nothing can be compared")
    split = SPLITS.get((division, kind, category, mg.norm(row["name"])), "")
    if split and mg.norm(split.split(" stays with ")[1]) != mg.norm(row["parent"]):
        row = {**row, "split": split}
    for level, said in mg.check(row, live, places):
        (stops if level in {"BLOCK", "DONE"} else notes).append(said)
    return stops, notes


def problems(rows: list[dict], live: list[dict], places: list[dict]) -> tuple[list[str], list[str]]:
    if not live or not places:
        return ["ColdLion or DesignFlow gave no values, so nothing can be compared"], []
    stops, notes = [], []
    for row in rows:
        wrong, known = value_stops(row, live, places)
        stops += [f"{row['name']}: {why}" for why in wrong]
        notes += [f"{row['name']}: {why}" for why in known]
    return stops, notes

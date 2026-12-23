#!/usr/bin/env python3
"""Plan a restaurant order from a menu: the pick, the math, the traps, and what to ask the server.

Usage:
  python3 scripts/menu.py .menu/menu.txt --budget 25 --diet vegetarian
  python3 scripts/menu.py .menu/menu.txt --total-budget 60 --people 2 --diet "peanut allergy"   # $60 for the whole table
  python3 scripts/menu.py .menu/menu.txt --budget 60 --total-budget --people 2                  # same thing, as a switch
  python3 scripts/menu.py .menu/menu.txt --diet "peanut allergy" --allergy-who "my friend"      # "My friend has a peanut allergy..."
  python3 scripts/menu.py .menu/menu.txt                       # no budget, no diet: just the best order + traps
  python3 scripts/menu.py --demo                               # made-up taqueria menu, $25, vegetarian, 1 person

Reads a menu as text, one dish per line with its price (Claude types out a menu photo first; unreadable
prices are written [?] and never guessed). Understands $12, 12.50, 12, MP / market price, "+$3 add chicken",
sizes like "S/L 9/14" or "Cup 5 / Bowl 8", section headers, descriptions on the next line, and text pasted
from delivery apps (name / description / price on separate lines).

It marks every dish SAFE / ASK / NO for each diet (allergies are never SAFE from a menu: at best ASK),
works out the most food you can order inside the budget once tax and tip are added, finds the traps
(market price, add-ons, sharing sizes, sides not included, combos that cost more than their parts, dishes
priced far above their section, service charges), builds the best order, a cheaper option and a splurge,
and writes .menu/plan.json. All numbers come from here; nothing is estimated.
"""
import argparse
import json
import re
import statistics
import sys
from decimal import Decimal, ROUND_HALF_UP, ROUND_FLOOR
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "references"
SAMPLES = ROOT / "samples"
DEFAULT_TAX, DEFAULT_TIP = 9.0, 18.0


class MenuError(ValueError):
    pass


def _load(name):
    return json.loads((REF / name).read_text(encoding="utf-8"))


DIET_REF = _load("diet-keywords.json")
WORDS = _load("menu-words.json")


def r2(x):
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def money(x, cur="$"):
    return f"{cur}{x:,.2f}"


# ---------- word matching ----------

_RX = {}
NEGATORS = re.compile(r"(?:\bno|\bwithout|\bhold the|\bsans|\bminus|\bfree of|\bnot|\bsub(?:stitute)? for|\binstead of)\s+(?:[a-z]+\s+){0,1}$")


def word_rx(w):
    if w not in _RX:
        if w.startswith("re:"):
            _RX[w] = re.compile(w[3:], re.I)
        else:
            esc = re.escape(w.lower()).replace(r"\ ", r"[\s-]+").replace("'", "['’]")
            tail = r"(?:s|es)?(?![a-z])" if re.search(r"[a-z]$", w.lower()) else ""
            head = r"(?<![a-z])" if re.match(r"[a-z]", w.lower()) else ""
            _RX[w] = re.compile(head + esc + tail, re.I)
    return _RX[w]


def expand(words):
    out = []
    for w in words:
        if isinstance(w, str) and w.startswith("@"):
            out.extend(DIET_REF["groups"][w[1:]])
        else:
            out.append(w)
    return out


def find_hits(words, text, negation=True):
    """Whole-word hits, longest first, skipping 'no bacon' / 'gluten-free' style negations."""
    found = []
    for w in words:
        for m in word_rx(w).finditer(text):
            before = text[max(0, m.start() - 22):m.start()].lower()
            after = text[m.end():m.end() + 6].lower()
            if negation and (NEGATORS.search(before) or re.match(r"[\s-]free\b", after)):
                continue
            found.append((m.start(), m.end(), m.group(0).strip().lower() if w.startswith("re:") else w))
    found.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept, last_end = [], -1
    for s, e, w in found:
        if s >= last_end:
            kept.append((s, e, w))
            last_end = e
    return kept


def any_hit(words, text, negation=True):
    return bool(find_hits(words, text, negation))


# ---------- prices ----------

CUR = r"[$€£¥]"
NUM = r"\d{1,4}(?:[.,]\d{1,2})?"
PRICE = rf"(?:{CUR}\s?{NUM}|{NUM}\s?{CUR}|{NUM})\.?"
UNK = r"(?:[$€£]?\s?\[\s*\?\s*\]|[$€£]\s?\?+|\?{2,})"
PTOK = rf"(?:{PRICE}|{UNK})"
MPRX = r"(?:m\.\s?p\.?|\bmp\b|\bmkt\b|market(?:\s+price)?|\ba\.q\.|\baq\b|seasonal price|price varies|ask (?:your )?server|ask for price)"
LABEL = (r"(?:sm|small|sml|med|medium|md|lg|large|lrg|reg|regular|half|full|cup|bowl|single|double|triple|mini|glass|"
         r"bottle|btl|pint|pitcher|carafe|slice|pie|whole|xl|s|m|l|\d+\s?(?:pc|pcs|piece|pieces|oz|in|inch|ct)|\d+\")\.?")
SIZE_A = re.compile(rf"(?P<labels>[A-Za-z]{{1,6}}\.?(?:\s*/\s*[A-Za-z]{{1,6}}\.?)+)\s*:?\s+(?P<prices>{PTOK}(?:\s*/\s*{PTOK})+)\s*$")
SIZE_B = re.compile(rf"(?P<pairs>(?:(?<![A-Za-z]){LABEL}\s*:?\s*{PTOK}\s*(?:[/|·,]\s*|\s+))+{LABEL}\s*:?\s*{PTOK})\s*$", re.I)
PAIR = re.compile(rf"(?<![A-Za-z])({LABEL})\s*:?\s*({PTOK})", re.I)
SIZE_C = re.compile(rf"(?P<prices>{PTOK}(?:\s*[/|]\s*{PTOK})+)\s*$")
SINGLE = re.compile(rf"(?P<price>{PTOK}|{MPRX})\s*$", re.I)
MID = re.compile(rf"^(?P<name>[^$€£]*?[A-Za-z][^$€£]*?)\s+(?P<price>{CUR}\s?{NUM}|{NUM}|{MPRX})\.?\s*(?:—|–|-|:|\||·)\s+(?P<desc>[A-Za-z(].{{3,}})$", re.I)
START = re.compile(rf"^(?P<price>{CUR}\s?{NUM})\s+(?P<name>[A-Za-z].*)$")
BAD_BEFORE_BARE = {"serves", "feeds", "for", "of", "x", "level", "size", "no", "number", "party", "up", "to", "choose", "pick",
                   "any", "set", "with", "de", "the", "and", "or", "plus", "parties", "groups", "over", "under", "ages", "age",
                   "table", "tables", "orders", "order", "pieces", "piece", "#"}


def parse_num(tok):
    t = re.sub(r"[$€£¥\s]", "", tok).rstrip(".")
    if "?" in t or not t:
        return None
    if re.fullmatch(r"\d+,\d{1,2}", t):
        t = t.replace(",", ".")
    t = t.replace(",", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return v


def _bare(tok):
    return not re.search(r"[$€£¥]|\.\d", tok)


def _label_name(i, n):
    return (["smaller", "larger"] if n == 2 else ["small", "medium", "large"] if n == 3 else [f"size {k + 1}" for k in range(n)])[i]


def split_price(s):
    """Find a price block at the end of s. Returns (name_part, pinfo) or None."""
    for rx, kind in ((SIZE_A, "a"), (SIZE_B, "b"), (SIZE_C, "c"), (SINGLE, "s")):
        m = rx.search(s)
        if not m:
            continue
        start = m.start()
        name = s[:start]
        if start > 0 and not re.match(r"[\s\-–—:|.…·(,]", s[start - 1]) and not (kind == "s" and re.match(CUR, m.group(0))):
            continue
        info = {"price": None, "text": m.group(0).strip(), "market": False, "unknown": False, "sizes": []}
        if kind == "a":
            labels = [x.strip(" .") for x in m.group("labels").split("/")]
            prices = [x.strip() for x in m.group("prices").split("/")]
            if len(labels) != len(prices):
                continue
            info["sizes"] = [{"label": l, "price": parse_num(p)} for l, p in zip(labels, prices)]
        elif kind == "b":
            pairs = PAIR.findall(m.group("pairs"))
            if len(pairs) < 2:
                continue
            info["sizes"] = [{"label": l.strip(" ."), "price": parse_num(p)} for l, p in pairs]
        elif kind == "c":
            prices = [x.strip() for x in re.split(r"[/|]", m.group("prices"))]
            if all(_bare(p) for p in prices) and name.strip() and name.split()[-1].lower() in BAD_BEFORE_BARE:
                continue
            info["sizes"] = [{"label": _label_name(i, len(prices)), "price": parse_num(p)} for i, p in enumerate(prices)]
        else:
            tok = m.group("price")
            if re.fullmatch(MPRX, tok.strip(), re.I):
                info["market"] = True
            elif re.fullmatch(UNK, tok.strip()):
                info["unknown"] = True
            else:
                v = parse_num(tok)
                if v is None:
                    continue
                if _bare(tok):
                    words = name.strip().split()
                    if re.search(r"\d\s*[-–]\s*$", name):
                        continue
                    if words and (words[-1].lower().strip("(:") in BAD_BEFORE_BARE or re.search(r"[#x×]$", words[-1].lower())):
                        continue
                    if v > 300 or v == 0:
                        continue
                info["price"] = v
        if info["sizes"]:
            known = [z["price"] for z in info["sizes"] if z["price"] is not None]
            if any(p is not None and (p > 500 or p == 0) for p in known):
                continue
            info["price"] = min(known) if known else None
            info["unknown"] = not known
        return name, info
    return None


# ---------- lines ----------

TAG_LINE = re.compile(r"^(?:#\d+\s*)?(?:most (?:liked|ordered|popular)|popular|best ?-?seller|chef'?s (?:pick|special|choice)|staff pick|new!?|"
                      r"spicy|house (?:favou?rite|special)|customer favou?rite|fan favou?rite|vegan|vegetarian|gluten[- ]free|v|vg|gf|"
                      r"\(v\)|\(vg\)|\(gf\)|must[- ]try|recommended|signature|👍|★|⭐)(?:\s*[·•|]\s*\S.*)?$", re.I)
ADDON_LINE = re.compile(r"^\s*(?:\+|add\b|add-?ons?\b|extras?\s*:|toppings?\s*:|make it\b|upgrade\b|sub\b|substitute\b)", re.I)
ADDON_PATS = [
    re.compile(rf"\b(?:add|with|w/|sub(?:stitute)?|upgrade(?: to)?|make it(?: a)?)\s+(?P<label>[a-z][a-z &'’-]{{1,30}}?)\s*(?:for\s+)?(?:\+\s*)?(?P<p>{CUR}\s?\d+(?:\.\d{{1,2}})?|\+?\d+(?:\.\d{{1,2}})?)(?![\d.%])", re.I),
    re.compile(rf"\+\s*(?P<p>{CUR}?\s?\d+(?:\.\d{{1,2}})?)\s*(?:to\s+|for\s+)?(?:add\s+)?(?P<label>[a-z][a-z &'’-]{{1,30}})", re.I),
    re.compile(rf"(?P<label>[a-z][a-z &'’-]{{1,30}}?)\s*\+\s*(?P<p>{CUR}?\s?\d+(?:\.\d{{1,2}})?)(?![\d.%])", re.I),
]
CHOICE = re.compile(r"\b(?:choice of|choose(?: a| an| your| from| one| any)?|pick(?: a| your| one)|options?:)\s+([^.;]+?)(?=\.|;|, then|$)", re.I)
OR_CHOICE = re.compile(r"\b([a-z]+(?:,\s*[a-z]+)*\s+or\s+[a-z]+)\b(?=\s+[a-z]+)", re.I)


def section_kind(name):
    low = name.lower()
    for kind in ("kids", "addon", "drink", "dessert", "side", "starter", "main"):
        if any(word_rx(w).search(low) for w in WORDS["section_kinds"][kind]):
            return kind
    return None


def item_kind_override(name):
    """Only explicit phrases ('soup of the day', 'side salad') move a dish out of its section's kind."""
    return "starter" if any(word_rx(w).search(name) for w in WORDS["item_kinds"]["starter"]) else None


def item_kind_by_name(name):
    for kind in ("drink", "dessert", "side"):
        if any(word_rx(w).search(name) for w in WORDS["item_kinds"][kind]):
            return kind
    return "main"


def prettify(name):
    letters = re.sub(r"[^A-Za-z]", "", name)
    if letters.isupper() and len(letters) > 2:
        return " ".join(w.capitalize() if not re.match(r"^[&+/-]$", w) else w for w in name.split())
    return name


def clean_line(raw):
    s = raw.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("\t", "  ")
    s = re.sub(r"\s*(?:\.{2,}|…+|·{2,}|_{3,}|-{3,})\s*", "  ", s)
    s = re.sub(r"^\s*(?:[-*•▪◦]|\d{1,2}[.)])\s+", "", s)
    return s.strip()


def is_header(raw, text):
    t = text.strip()
    r = raw.strip()
    if not re.search(r"[A-Za-z]", t) or len(t) > 60:
        return False
    if re.match(r"^#{1,6}\s+\S", r) or re.match(r"^(?:[=~*-]){2,}.*(?:[=~*-]){2,}$", r):
        return True
    if re.match(r"^\*\*[^*]+\*\*:?$", r) or re.match(r"^__[^_]+__:?$", r) or re.match(r"^\[[^\]?]+\]$", r):
        return True
    core = re.sub(r"\([^)]*\)", "", t).strip()
    letters = re.sub(r"[^A-Za-z]", "", core)
    words = core.split()
    if letters.isupper() and len(letters) >= 3 and len(words) <= 6:
        return True
    if t.endswith(":") and len(words) <= 5:
        return True
    if section_kind(core) and len(words) <= 4 and core[:1].isupper() and "," not in core:
        return True
    return False


def header_name(text):
    t = re.sub(r"^[#=~*\[\s_-]+|[#=~*\]\s_:-]+$", "", text.strip())
    note = None
    m = re.search(r"\(([^)]*)\)\s*$", t)
    if m:
        note = m.group(1).strip()
        t = t[:m.start()].strip()
    m2 = re.match(r"^(.*?)\s+[-–—]\s+(.+)$", t)
    if m2 and len(m2.group(2).split()) >= 2:
        t, note = m2.group(1), (note + "; " if note else "") + m2.group(2)
    return prettify(t.strip(" :-")), note


def clean_name(name):
    tags, extra_desc = [], []
    s = name.strip()
    for sym in ("★", "⭐", "🌶️", "🌶", "🌱", "🔥", "👍"):
        if sym in s:
            tags.append({"★": "★", "⭐": "★", "🌶️": "spicy", "🌶": "spicy", "🌱": "plant-based", "🔥": "spicy", "👍": "popular"}[sym])
    m = re.search(r"[★⭐🌶🌱🔥👍]", s)
    if m:
        tail = re.sub(r"[★⭐🌶🌱🔥👍\ufe0f]", " ", s[m.start():]).strip(" -–—:|·")
        s = s[:m.start()]
        if tail:
            tags.append(tail)
    for mk in re.findall(r"[\(\[]\s*(v|vg|ve|gf|df|v\+|veg|vegan|vegetarian|spicy|new|hot|mild|n|contains nuts)\s*[\)\]]", s, re.I):
        tags.append(mk.upper() if len(mk) <= 3 else mk.lower())
    s = re.sub(r"[\(\[]\s*(?:v|vg|ve|gf|df|v\+|veg|vegan|vegetarian|spicy|new|hot|mild|n|contains nuts)\s*[\)\]]", "", s, flags=re.I)
    for paren in re.findall(r"\(([^)]*)\)", s):
        if any_hit(WORDS["popular"] + WORDS["signature"], paren.lower(), negation=False) and len(paren.split()) <= 4:
            tags.append(paren.strip())
            s = s.replace(f"({paren})", "")
        elif len(paren.split()) >= 3 or re.search(r"[a-z]{4,}", paren) and not re.search(r"\d", paren):
            extra_desc.append(paren.strip())
            s = s.replace(f"({paren})", "")
    m = re.search(r"\s+(for the table|to share|family[- ]style|for two)\s*$", s, re.I)
    if m:
        tags.append(m.group(1).lower())
        s = s[:m.start()]
    s = re.sub(r"\*\*|__|`", "", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—:|·,*")
    return prettify(s), tags, extra_desc


def split_pipe(line):
    if line.count("|") < 1:
        return None
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if len(cells) < 2:
        return None
    if all(re.fullmatch(r":?-{2,}:?", c) or not c for c in cells):
        return "skip"
    if all(c.lower() in {"item", "name", "dish", "price", "cost", "description", "desc", "notes", ""} for c in cells):
        return "skip"
    for i, c in enumerate(cells):
        if i == 0:
            continue
        sp = split_price(c)
        if sp and not sp[0].strip():
            name = " ".join(x for x in cells[:i] if x)
            desc = ", ".join(x for x in cells[i + 1:] if x)
            return name, sp[1], desc
    return None


LEGEND_SYM = r"(?:[^\w\s=:,;|()\[\]]{1,3}\ufe0f?(?:\s?[^\w\s=:,;|()\[\]]\ufe0f?){0,2}|[\(\[]\s*[A-Za-z+]{1,3}\s*[\)\]]|[A-Z]{1,3}\+?)"
LEGEND_PAIR = rf"{LEGEND_SYM}\s*(?:=|:)\s*[A-Za-z][A-Za-z '’&/-]{{1,30}}?"
LEGEND_LINE = re.compile(rf"^(?:(?:key|legend|symbols?)\s*[:=-]\s*)?{LEGEND_PAIR}(?:\s*(?:[,;|·•]|\s{{2,}})\s*{LEGEND_PAIR})*\s*\.?$", re.I)


def is_legend(text):
    """'🌶 = spicy', '(V) = vegetarian, (GF) = gluten-free', 'Key: ★ house favorite' -> a menu-wide key, not a dish note."""
    t = text.strip()
    if re.match(r"^(?:key|legend|symbols?)\s*[:=-]", t, re.I) and len(t.split()) <= 20:
        return True
    if "=" not in t and not re.match(rf"^{LEGEND_SYM}\s*:", t):
        return False
    m = LEGEND_LINE.match(t)
    if not m:
        return False
    first = re.match(LEGEND_SYM, t)
    # 'GF: gluten-free' is a key; 'Note: ...' or 'Tacos: ...' isn't (the symbol has to be a symbol or 1-3 capitals)
    return bool(first) and (not first.group(0).isalpha() or first.group(0).isupper())


def classify(raw):
    if not raw.strip():
        return {"t": "blank"}
    text = clean_line(raw)
    if not text or (re.fullmatch(r"[\W_]+", text) and not re.fullmatch(UNK, text)):
        return {"t": "blank"}
    if is_legend(text):
        return {"t": "legend", "text": text}
    low = text.lower()
    if any(word_rx(w).search(low) for w in WORDS["fine_print"]):
        return {"t": "fine", "text": text}
    m = re.match(r"^\s*restaurant\s*[:=-]\s*(.+)$", text, re.I)
    if m:
        return {"t": "restaurant", "text": m.group(1).strip()}
    pipe = split_pipe(text)
    if pipe == "skip":
        return {"t": "blank"}
    if pipe:
        name, info, desc = pipe
        nm, tags, extra = clean_name(name)
        return {"t": "item", "name": nm, "price": info, "desc": [d for d in [desc] + extra if d], "tags": tags, "raw": text}
    sp = split_price(text)
    if sp and not re.search(r"[A-Za-z]{2}", sp[0]):
        return {"t": "price", "price": sp[1], "raw": text}
    if ADDON_LINE.match(text) and re.search(r"\d", text):
        adds = parse_addons(text)[0]
        if adds:
            return {"t": "addon", "addons": adds, "raw": text}
    if TAG_LINE.match(text) and len(text.split()) <= 5 and not (sp and sp[1].get("price")):
        return {"t": "tag", "text": text.strip("#*_ ")}
    if sp and _is_desc_with_addon(sp[0]):
        return {"t": "text", "text": text}
    if sp:
        name, info = sp
        desc = []
        mm = re.match(r"^(.*?\S)\s+(?:—|–|-|:)\s+(.+)$", name.strip())
        if mm and len(mm.group(1).split()) <= 6 and len(mm.group(2).split()) >= 2 and not re.search(r"\d\s*$", mm.group(1)):
            name, desc = mm.group(1), [mm.group(2)]
        elif ":" in name and len(name.split()) > 8:
            a, b = name.split(":", 1)
            name, desc = a, [b.strip()]
        nm, tags, extra = clean_name(name)
        if re.search(r"[A-Za-z]{2}", nm):
            return {"t": "item", "name": nm, "price": info, "desc": desc + extra, "tags": tags, "raw": text}
    m = MID.match(text)
    if m:
        name = m.group("name")
        words = name.split()
        tok = m.group("price")
        if not (_bare(tok) and words and words[-1].lower() in BAD_BEFORE_BARE):
            v = parse_num(tok) if not re.fullmatch(MPRX, tok, re.I) else None
            info = {"price": v, "text": tok, "market": v is None, "unknown": False, "sizes": []}
            if v is None or 0 < v <= 300:
                nm, tags, extra = clean_name(name)
                return {"t": "item", "name": nm, "price": info, "desc": [m.group("desc")] + extra, "tags": tags, "raw": text}
    m = START.match(text)
    if m:
        nm, tags, extra = clean_name(m.group("name"))
        return {"t": "item", "name": nm, "price": {"price": parse_num(m.group("price")), "text": m.group("price"), "market": False,
                                                    "unknown": False, "sizes": []}, "desc": extra, "tags": tags, "raw": text}
    if is_header(raw, text):
        name, note = header_name(text)
        return {"t": "header", "name": name, "note": note, "raw": text}
    return {"t": "text", "text": text}


def _is_desc_with_addon(name_part):
    """'cheese enchiladas, crema. add chicken +' -> the price belongs to an add-on, so the line is a description."""
    n = name_part.strip()
    if n.endswith("+") or re.search(r"[.,;(]\s*(?:add|extra|sub|substitute|upgrade|make it)\b[^.,;:]{0,25}?\s*(?:for)?\s*$", n, re.I):
        return True
    return bool(n[:1].islower() and n.count(",") >= 2)


def parse_addons(text):
    """Find add-ons like '+$3 add bacon', 'add chicken +2.50', 'steak +2'. Returns (addons, text_without_them)."""
    adds, s = [], text
    if re.match(r"^\s*(?:add-?ons?|extras?|toppings?|add)\s*:", s, re.I):
        body = s.split(":", 1)[1]
        for part in re.split(r",|;|/|·", body):
            sp = split_price(part.strip())
            if sp and re.search(r"[A-Za-z]{2}", sp[0]) and sp[1]["price"] is not None:
                adds.append({"label": re.sub(r"^(?:add|or|and)\s+", "", sp[0].strip(" +-:"), flags=re.I).strip(), "price": sp[1]["price"]})
        if adds:
            return adds, ""
    for rx in ADDON_PATS:
        while True:
            m = rx.search(s)
            if not m:
                break
            label = re.sub(r"^(?:or|and|add|extra|w/|with)\s+", "", m.group("label").strip(" +-:,"), flags=re.I).strip()
            label = re.sub(r"\s+(?:for|to|add)$", "", label)
            p = parse_num(m.group("p").lstrip("+"))
            if label and p is not None and 0 < p <= 100:
                adds.append({"label": label, "price": p})
            s = s[:m.start()] + " " + s[m.end():]
    return adds, re.sub(r"\(\s*\)|\s{2,}", " ", s).strip()


# ---------- assembling the menu ----------

def looks_like_name(line):
    return len(line.split()) <= 6 and "," not in line and line[:1].isupper()


def split_multi(line):
    """'Coke 2.50    Sprite 2.50' (two dishes on one line, 3+ spaces or a tab apart) -> two lines."""
    segs = [x for x in re.split(r"\s{3,}|\t+", line.strip()) if x.strip()]
    if len(segs) < 2 or "|" in line:
        return [line]
    for seg in segs:
        sp = split_price(seg.strip())
        if not sp or not re.search(r"[A-Za-z]{2}", sp[0]) or re.fullmatch(LABEL, sp[0].strip(), re.I):
            return [line]
    return segs


def _title_header(text):
    """'Antipasti' or 'House Specials' on its own line, right before a priced dish."""
    words = text.split()
    return (1 <= len(words) <= 3 and not re.search(r"[\d,.;:()&+/]", text)
            and all(w[:1].isupper() for w in words if len(w) >= 3) and len(text) >= 4)


def _looks_like_desc(text):
    return "," in text or text[:1].islower() or len(text.split()) > 6


def _header_is_name(lines, i):
    """In pasted delivery-app menus, 'Pho Tai' / 'Rare steak, rice noodles' / '$14.95' is a dish, not a section."""
    rest = [l for l in lines[i + 1:i + 4] if l["t"] != "tag"]
    if not rest:
        return False
    if rest[0]["t"] == "price":
        return True
    return (len(rest) >= 2 and rest[0]["t"] == "text" and _looks_like_desc(rest[0]["text"]) and rest[1]["t"] == "price")


def parse_menu(text):
    if not text or not text.strip():
        raise MenuError("the menu is empty")
    raw_lines = []
    for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw_lines.extend(split_multi(l))
    lines = [classify(l) for l in raw_lines]
    lines = [l for l in lines if l["t"] != "blank"]
    for i, l in enumerate(lines):
        nxt = next((x for x in lines[i + 1:] if x["t"] != "blank"), None)
        if l["t"] == "text" and nxt and nxt["t"] == "item" and _title_header(l["text"]):
            name, note = header_name(l["text"])
            lines[i] = {"t": "header", "name": name, "note": note, "raw": l["text"]}
    n_item = sum(l["t"] == "item" for l in lines)
    n_price = sum(l["t"] == "price" for l in lines)
    stacked = n_price >= 2 and n_price >= n_item
    restaurant, fine, preamble, legend = None, [], [], []
    sections, cur_sec, cur_item = [], None, None
    buffer, pending_tags = [], []

    def new_section(name, note=None, kind=None):
        sec = {"name": name, "notes": [note] if note else [], "items": [], "addons": [], "kind": kind}
        sections.append(sec)
        return sec

    def add_item(name, info, desc, tags, raw):
        nonlocal cur_sec, cur_item, pending_tags
        if cur_sec is None:
            cur_sec = new_section("Menu")
        it = {"name": name, "pinfo": info, "desc": list(desc), "tags": list(tags) + pending_tags, "addons": [], "raw": raw}
        pending_tags = []
        cur_sec["items"].append(it)
        cur_item = it
        return it

    for i, l in enumerate(lines):
        t = l["t"]
        nxt = lines[i + 1]["t"] if i + 1 < len(lines) else None
        if t == "restaurant":
            restaurant = l["text"]
        elif t == "fine":
            fine.append(l["text"])
        elif t == "legend":
            legend.append(l["text"])
        elif t == "header":
            if stacked and not buffer and _header_is_name(lines, i):
                buffer.append(l["raw"])
                continue
            if stacked and buffer and cur_sec is not None:
                cur_sec["notes"].extend(buffer)
            buffer = []
            cur_sec = new_section(l["name"], l["note"])
            cur_item = None
        elif t == "item":
            if stacked and buffer:
                (cur_item["desc"] if cur_item else (cur_sec["notes"] if cur_sec else preamble)).extend(buffer)
                buffer = []
            add_item(l["name"], l["price"], l["desc"], l["tags"], l["raw"])
        elif t == "tag":
            if stacked or cur_item is None:
                pending_tags.append(l["text"])
            else:
                cur_item["tags"].append(l["text"])
        elif t == "addon":
            if cur_item is not None and not (stacked and buffer):
                cur_item["addons"].extend(l["addons"])
            elif cur_sec is not None:
                cur_sec["addons"].extend(l["addons"])
        elif t == "text":
            if stacked:
                buffer.append(l["text"])
            elif cur_item is not None:
                cur_item["desc"].append(l["text"])
            elif cur_sec is not None:
                cur_sec["notes"].append(l["text"])
            else:
                preamble.append(l["text"])
        elif t == "price":
            info = l["price"]
            if stacked:
                if buffer:
                    nm, tags, extra = clean_name(buffer[0])
                    add_item(nm, info, buffer[1:] + extra, tags, " / ".join(buffer))
                    buffer = []
                elif cur_item is not None and cur_item["pinfo"] is None:
                    cur_item["pinfo"] = info
                continue
            if cur_item is not None and cur_item["desc"]:
                idx = max((k for k, d in enumerate(cur_item["desc"]) if looks_like_name(d)), default=None)
                if idx is not None:
                    nm, tags, extra = clean_name(cur_item["desc"][idx])
                    rest = cur_item["desc"][idx + 1:]
                    cur_item["desc"] = cur_item["desc"][:idx]
                    add_item(nm, info, rest + extra, tags, nm)
                    continue
            if cur_sec is not None and not cur_sec["items"] and cur_sec["notes"]:
                notes = cur_sec["notes"]
                nm, tags, extra = clean_name(notes[0])
                cur_sec["notes"] = []
                add_item(nm, info, notes[1:] + extra, tags, nm)
            elif cur_sec is not None and not cur_sec["items"] and sections.index(cur_sec) > 0:
                name = cur_sec["name"]
                sections.pop()
                cur_sec = sections[-1]
                add_item(name, info, [], [], name)
    if stacked and buffer and cur_sec is not None:
        cur_sec["notes"].extend(buffer)

    # restaurant name: a first "section" with no dishes and no menu-ish name
    first_is_title = bool(lines) and lines[0]["t"] == "header"
    if (sections and not sections[0]["items"] and not sections[0]["addons"] and len(sections) > 1
            and (first_is_title or not section_kind(sections[0]["name"]))):
        first = sections.pop(0)
        restaurant = restaurant or first["name"]
        preamble = first["notes"] + preamble
    if not restaurant and preamble and looks_like_name(preamble[0]) and len(preamble[0].split()) <= 5:
        restaurant = prettify(preamble.pop(0))
    sections = [s for s in sections if s["items"] or s["addons"]]
    items = [it for s in sections for it in s["items"]]
    if not any(it["pinfo"] and (it["pinfo"]["price"] is not None or it["pinfo"]["market"] or it["pinfo"]["unknown"]) for it in items):
        raise MenuError("couldn't find any dishes with prices. Put one dish per line with its price at the end, like 'Carnitas Tacos  9.50'")
    cur_counts = {}
    for c in re.findall(CUR, text):
        cur_counts[c] = cur_counts.get(c, 0) + 1
    currency = max(cur_counts, key=cur_counts.get) if cur_counts else "$"
    return {"restaurant": restaurant, "sections": sections, "fine_print": fine, "preamble": preamble, "currency": currency,
            "format": "stacked" if stacked else "inline", "legend": legend}


# ---------- diets ----------

def diet_index():
    idx = {}
    for key, d in DIET_REF["diets"].items():
        idx[key] = key
        for a in d.get("aliases", []):
            idx[a.lower()] = key
    return idx


def resolve_diet(key, custom=None):
    if custom:
        return custom
    d = dict(DIET_REF["diets"][key])
    ask = {}
    for w, q in d.get("ask", {}).items():
        for x in expand([w]):
            ask.setdefault(x, q)
    return {"key": key, "label": d["label"], "term": d["term"], "allergy": d["allergy"], "default": d.get("default", "ASK"),
            "default_why": d.get("default_why"), "default_question": d.get("default_question"), "question": d.get("question"),
            "marks": d.get("marks", []), "no": expand(d["no"]), "ask": ask, "note": d.get("note"),
            "meat_dairy_rule": d.get("meat_dairy_rule", False), "always_ask": d.get("always_ask", False), "custom": False}


def parse_diets(tokens):
    """'vegetarian', 'peanut allergy', 'no cilantro', 'allergic to mushrooms' -> diet dicts."""
    idx = diet_index()
    out, seen = [], set()
    parts = []
    for t in tokens or []:
        parts.extend(p for p in re.split(r",|;|\band\b(?! cheese)|\+", t) if p.strip())
    for p in parts:
        raw = re.sub(r"\s+", " ", p.strip().lower().replace("’", "'"))
        allergic = bool(re.search(r"allerg|anaphyla|epipen|severe", raw))
        key = idx.get(raw)
        core = re.sub(r"\b(?:severe|mild|allergy|allergies|allergic(?: to)?|intolerance|intolerant|i'm|im|i am|have an?|"
                      r"can't have|cant have|don't eat|dont eat|no|avoid|avoiding|without|free|anaphylactic|epipen)\b|-free", " ", raw)
        core = re.sub(r"\s+", " ", core).strip()
        if not key:
            key = idx.get(core) or idx.get(core.rstrip("s")) or idx.get(core + "s")
            if key and allergic and DIET_REF["diets"][key].get("allergy_variant"):
                key = DIET_REF["diets"][key]["allergy_variant"]
        if key:
            if key not in seen:
                seen.add(key)
                out.append(resolve_diet(key))
            continue
        word = core or raw
        if re.search(r"[^s]s$", word) and len(word) > 4:
            word = word[:-1]
        if not re.search(r"[a-z]{2}", word):
            continue
        ckey = ("allergy:" if allergic else "avoid:") + word
        if ckey in seen:
            continue
        seen.add(ckey)
        if allergic:
            out.append({"key": ckey, "label": f"{word} allergy", "term": word, "allergy": True, "default": "ASK", "default_why": None,
                        "default_question": None, "always_ask": False, "question": f"I have a {word} allergy. Is there any {word} in the {{item}}?",
                        "marks": [], "no": [word], "ask": {}, "note": None, "meat_dairy_rule": False, "custom": True})
        else:
            out.append({"key": ckey, "label": f"no {word}", "term": word, "allergy": False, "default": "SAFE", "default_why": None,
                        "default_question": None, "always_ask": False, "question": None, "marks": [], "no": [word], "ask": {}, "note": None,
                        "meat_dairy_rule": False, "custom": True})
    return out


PLURAL_WHO = re.compile(r"^(?:we|they|us|both|all)\b|\b(?:and|both)\b|\b(?:kids|friends|parents|children|sons|daughters|guests|"
                        r"twins|girls|boys|folks|grandparents|roommates|cousins|siblings|brothers|sisters)$", re.I)
WHO_NOUNS = (r"friend|partner|kid|son|daughter|wife|husband|spouse|girlfriend|boyfriend|fianc[ée]e?|mom|dad|mother|father|brother|sister|"
             r"roommate|date|child|baby|toddler|niece|nephew|cousin|grandma|grandpa|grandmother|grandfather|aunt|uncle|boss|"
             r"coworker|co-worker|colleague|guest|client|plus[- ]one|little one|parents|kids|friends|children|guests")
WHO_RX = re.compile(rf"\b((?:my|our)\s+(?:\w+\s+)?(?:{WHO_NOUNS})s?)\s+(?:has|have|is|are|can'?t|cannot|'s)\b", re.I)
NAME_WHO_RX = re.compile(r"\b([A-Z][a-z]{1,20})\s+(?:has an? [\w -]{0,30}?allerg|has celiac|is allergic|can'?t (?:have|eat))")


def detect_allergy_who(request):
    """'two of us, my friend has a peanut allergy' -> 'my friend'. None means the person asking ('I have ...')."""
    if not request:
        return None
    m = WHO_RX.search(request)
    if m:
        return m.group(1).strip()
    m = NAME_WHO_RX.search(request)
    if m and m.group(1) not in ("I", "We", "They", "He", "She", "It", "This", "That", "Everyone", "Nobody", "Someone"):
        return m.group(1)
    return None


def allergy_voice(q, who):
    """Turn 'I have a peanut allergy. ...' into 'My friend has a peanut allergy. ...' when it's someone else's allergy."""
    if not q or not who:
        return q
    w = re.sub(r"\s+", " ", who.strip())
    if w.lower() in ("i", "me", "myself", "mine", "i'm", "im"):
        return q
    verb = "have" if PLURAL_WHO.search(w) else "has"
    w = w[0].upper() + w[1:]
    return re.sub(r"^I have\b", f"{w} {verb}", q)


def evaluate(it, diet, cleared=()):
    scan = it["scan"]
    hits = find_hits(diet["no"], scan)
    choose = None
    if hits and it.get("choices"):
        for seg_s, seg_e, options in it["choices"]:
            if all(seg_s <= h[0] < seg_e for h in hits):
                ok = [o for o in options if o and not any_hit(diet["no"], o)]
                if ok:
                    choose, hits = ok[0], []
                break
    if hits:
        return {"status": "NO", "why": sorted({h[2] for h in hits}), "trigger": True, "questions": [], "choose": None}
    if diet.get("meat_dairy_rule"):
        if any_hit(expand(["@MEAT"]), scan) and any_hit(expand(["@DAIRY"]), scan):
            return {"status": "NO", "why": ["mixes meat and dairy"], "trigger": True, "questions": [], "choose": None}
    ask_hits = find_hits(list(diet["ask"].keys()), scan)
    if not (diet["allergy"] or diet.get("always_ask")):
        ask_hits = [h for h in ask_hits if not any(c.lower() in h[2].lower() or h[2].lower() in c.lower() for c in cleared)]
    marked = any(word_rx(m).search(it["raw_low"]) for m in diet.get("marks", []))
    name = it["name"]
    if diet["allergy"] or diet.get("always_ask"):
        q = (diet.get("question") or DEFAULT_ALLERGY_Q).format(item=name, term=diet["term"])
        return {"status": "ASK", "why": sorted({h[2] for h in ask_hits}) or ["allergies always need a word with the kitchen"],
                "trigger": bool(ask_hits), "questions": [q], "choose": choose, "allergy": bool(diet["allergy"])}
    if marked:
        return {"status": "SAFE", "why": ["the menu marks it"], "trigger": False, "questions": [], "choose": choose}
    if ask_hits:
        qs = []
        for h in ask_hits:
            q = diet["ask"].get(h[2]) or next((v for k, v in diet["ask"].items() if k.startswith("re:") and word_rx(k).fullmatch(h[2])), "")
            if q:
                q = q.format(item=name, word=scan[h[0]:h[1]])
                if q not in qs:
                    qs.append(q)
        return {"status": "ASK", "why": sorted({h[2] for h in ask_hits}), "trigger": True, "questions": qs, "choose": choose}
    if diet["default"] == "ASK" and it.get("kind") != "drink":
        qs = [diet["default_question"].format(item=name)] if diet.get("default_question") else []
        return {"status": "ASK", "why": [diet.get("default_why") or "check with the kitchen"], "trigger": False, "questions": qs, "choose": choose}
    return {"status": "SAFE", "why": [], "trigger": False, "questions": [], "choose": choose}


# ---------- enriching items ----------

def enrich(menu, diets, exclude=(), want=(), cleared=()):
    items, iid = [], 0
    all_prices = [it["pinfo"]["price"] for s in menu["sections"] for it in s["items"] if it["pinfo"] and it["pinfo"]["price"]]
    overall_med = statistics.median(all_prices) if all_prices else 0
    for s in menu["sections"]:
        s["kind_guess"] = section_kind(s["name"])
        note = " ".join(s["notes"])
        priced = [it["pinfo"]["price"] for it in s["items"] if it["pinfo"] and it["pinfo"]["price"]]
        s["median"] = r2(statistics.median(priced)) if priced else None
        s["note"] = note
        sec_popular = any_hit(WORDS["popular"] + WORDS["signature"], s["name"].lower(), negation=False)
        for it in s["items"]:
            iid += 1
            desc_raw = " ".join(it["desc"])
            adds, desc_clean = parse_addons(desc_raw)
            name_adds, _ = parse_addons(it["name"]) if re.search(r"\+\s*\$?\d", it["name"]) else ([], "")
            addons = it["addons"] + adds + name_adds
            pinfo = it["pinfo"] or {"price": None, "text": "", "market": False, "unknown": True, "sizes": []}
            kind = s["kind_guess"]
            if kind is None:
                kind = item_kind_by_name(it["name"].lower())
            if kind == "main":
                kind = item_kind_override(it["name"].lower()) or kind
            raw_low = (it["raw"] + " " + desc_raw + " " + " ".join(it["tags"])).lower().replace("’", "'")
            scan = f"{it['name']} . {desc_clean} . {note}".lower().replace("’", "'")
            choices = []
            for rx in (CHOICE, OR_CHOICE):
                for m in rx.finditer(scan):
                    opts = [o.strip(" ()") for o in re.split(r",|\bor\b|/|\(|\)|\band\b", m.group(1)) if o.strip(" ()")]
                    if len(opts) >= 2:
                        choices.append((m.start(1), m.end(1), opts))
            name_low, tags_low = it["name"].lower(), " ".join(it["tags"]).lower()
            whole = f"{name_low} {desc_raw.lower()} {tags_low}"
            sharing = any_hit(WORDS["sharing"], f"{name_low} {desc_raw.lower()}", negation=False)
            serves = None
            m = re.search(r"(?:serves|feeds|for)\s+(\d+)(?:\s*(?:-|–|to)\s*(\d+))?", whole)
            serves_max = None
            if m:
                serves = int(m.group(1))
                serves_max = int(m.group(2)) if m.group(2) else None
                sharing = sharing or serves >= 2
            elif re.search(r"\bfor (?:two|2)\b", whole):
                serves = 2
            elif sharing:
                serves = 2
            if sharing and serves is not None and serves < 2:
                sharing = False
            obj = {
                "id": f"i{iid}", "section": s["name"], "kind": kind, "name": it["name"], "price": pinfo["price"],
                "price_text": pinfo["text"], "market_price": pinfo["market"], "unreadable": pinfo["unknown"] and not pinfo["market"],
                "sizes": pinfo["sizes"], "addons": addons, "desc": desc_clean, "tags": it["tags"],
                "alcohol": kind == "drink" and any_hit(WORDS["alcohol"], name_low, negation=False),
                "sharing": bool(sharing), "serves": serves, "serves_text": f"{serves}-{serves_max}" if serves_max else (str(serves) if serves else None),
                "sides_not_included": any_hit(WORDS["sides_not_included"], f"{whole} {note.lower()}", negation=False),
                "toppings_extra": any_hit(WORDS["toppings_extra"], f"{desc_raw.lower()} {note.lower()}", negation=False),
                "includes_sides": False,
                "signature": any_hit(WORDS["signature"], f"{name_low} {tags_low}", negation=False),
                "popular": any_hit(WORDS["popular"], whole, negation=False) or sec_popular,
                "excluded": any_hit(list(exclude), whole, negation=False) if exclude else False,
                "wanted": len(find_hits(list(want), whole, negation=False)) if want else 0,
                "scan": scan, "raw_low": raw_low, "choices": choices, "section_median": s["median"],
            }
            lead = "|".join(re.escape(w) for w in WORDS["includes_sides"] if " " in w or w in ("includes", "included"))
            obj["includes_sides"] = (not obj["sides_not_included"] and obj["kind"] == "main" and bool(
                re.search(rf"(?:{lead})[^.;]{{0,40}}?\b(?:rice|beans|fries|salad|soup|sides?|chips|toast|potatoes|slaw|tortillas|bread)\b",
                          f"{name_low} {desc_raw.lower()} {note.lower()}")
                or re.search(r"\b(?:plate|platter|combo|set|meal)\b", name_low)))
            obj["pricey"] = bool(obj["price"] and s["median"] and len(priced) >= 3 and obj["price"] >= 1.6 * s["median"]
                                 and obj["price"] - s["median"] >= 5 and not obj["sharing"])
            obj["diet"] = {d["key"]: evaluate(obj, d, cleared) for d in diets}
            for a in obj["addons"]:
                a["no_for"] = [d["label"] for d in diets if any_hit(d["no"], a["label"].lower())]
            st = [v["status"] for v in obj["diet"].values()]
            obj["status"] = "NO" if "NO" in st else "ASK" if "ASK" in st else "SAFE"
            if obj["excluded"]:
                obj["status"] = "NO"
            if obj["status"] == "NO":
                obj["rank"] = 9
            elif any(v["status"] == "ASK" and v["trigger"] for v in obj["diet"].values()):
                obj["rank"] = 2
            elif obj["status"] == "ASK":
                obj["rank"] = 1
            else:
                obj["rank"] = 0
            obj["choose"] = next((v["choose"] for v in obj["diet"].values() if v.get("choose")), None)
            obj["score"] = score(obj)
            items.append(obj)
        s["kind"] = s["kind_guess"]
    # unknown sections: decide from the dishes in them
    for s in menu["sections"]:
        if s["kind"] is None:
            kinds = [it["kind"] for it in items if it["section"] == s["name"]]
            s["kind"] = max(set(kinds), key=kinds.count) if kinds else "main"
    return items, overall_med


def score(it):
    s = 0.0
    if it["signature"]:
        s += 3
    if it["popular"]:
        s += 2
    if it["includes_sides"]:
        s += 1
    if it["price"] and it["section_median"] and it["price"] <= it["section_median"]:
        s += 0.5
    if it["pricey"]:
        s -= 2
    s += 3 * it["wanted"]
    trig = sum(len(v["why"]) for v in it["diet"].values() if v["status"] == "ASK" and v["trigger"])
    s -= min(2.0, 0.5 * trig)
    return s


# ---------- fine print ----------

def parse_fine(lines, people):
    out = {"service_pct": None, "service_party_min": None, "service_applies": False, "card_fee_pct": None,
           "cash_only": False, "tax_included": False, "lines": lines}
    for l in lines:
        low = l.lower()
        m = (re.search(r"(\d{1,2}(?:\.\d+)?)\s*%[^.;]{0,40}?(?:gratuity|service charge|service fee|tip)", low)
             or re.search(r"(?:gratuity|service charge|service fee|auto-?grat)[^.;%]{0,40}?(\d{1,2}(?:\.\d+)?)\s*%", low))
        if m:
            out["service_pct"] = float(m.group(1))
            pm = re.search(r"(?:parties|party|groups|tables)\s+(?:of\s+)?(\d+)|(\d+)\s*(?:\+|or more)", low)
            out["service_party_min"] = int(pm.group(1) or pm.group(2)) if pm else None
            out["service_applies"] = out["service_party_min"] is None or people >= out["service_party_min"]
        m = re.search(r"(\d(?:\.\d+)?)\s*%[^.;]{0,30}(?:card|credit)", low) or re.search(r"(?:card|credit)[^.;%]{0,30}?(\d(?:\.\d+)?)\s*%", low)
        if m and not re.search(r"gratuity|service", low[:m.end()]):
            out["card_fee_pct"] = float(m.group(1))
        if "cash only" in low:
            out["cash_only"] = True
        if re.search(r"prices include tax|tax included|including tax", low):
            out["tax_included"] = True
    return out


# ---------- traps ----------

def norm(s):
    s = re.sub(r"\([^)]*\)", " ", s.lower().replace("&", " and "))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s)).strip()


def find_combos(items):
    out = []
    names = [(norm(it["name"]), it) for it in items if it["kind"] != "addon" and it["price"] and len(norm(it["name"])) >= 4]
    names.sort(key=lambda x: -len(x[0]))
    for it in items:
        if not it["price"]:
            continue
        text = norm(f"{it['name']} {it['desc']}")
        if not re.search(r"\bcombo|\bmeal\b|\bdeal\b|\bspecial\b|\bset\b|\bbundle|\+|\bcomes with\b|\bincludes\b", f"{it['name']} {it['desc']}".lower()):
            continue
        taken, parts = [], []
        for n, other in names:
            if other is it or n == norm(it["name"]):
                continue
            for m in re.finditer(rf"(?<![a-z]){re.escape(n)}(?![a-z])", text):
                if any(not (m.end() <= a or m.start() >= b) for a, b in taken):
                    continue
                taken.append((m.start(), m.end()))
                parts.append((m.start(), other))
                break
        parts = [o for _, o in sorted(parts, key=lambda x: x[0])]
        if len(parts) >= 2:
            total = r2(sum(p["price"] for p in parts))
            if it["price"] >= total - 0.001:
                out.append({"combo": it, "parts": parts, "parts_sum": total, "diff": r2(it["price"] - total)})
    return out


def build_traps(items, fine, pick_ids, backup_ids, people, cur, tip_note):
    traps = []
    involved = set(pick_ids) | set(backup_ids)

    def add(kind, detail, item=None, key=None, amount=None, relevant=False, **extra):
        t = {"kind": kind, "item": item["name"] if item else None, "item_id": item["id"] if item else None, "detail": detail,
             "key": key or (item["name"] if item else kind), "amount": amount, "relevant": bool(relevant)}
        t.update(extra)
        traps.append(t)

    # sides not included (one per section)
    seen_sec = set()
    for it in items:
        if it["sides_not_included"] and it["section"] not in seen_sec and it["kind"] == "main":
            seen_sec.add(it["section"])
            rel = any(x["section"] == it["section"] for x in items if x["id"] in involved)
            add("sides not included", f"{it['section']}: sides aren't included, so the price is just the {it['section'].lower()}.",
                key="sides", relevant=rel, section=it["section"])
    if fine["service_pct"] is not None:
        who = f"parties of {fine['service_party_min']}+" if fine["service_party_min"] else "every check"
        word = "service charge" if "service" in " ".join(fine["lines"]).lower() else "gratuity"
        add("service charge", f"The menu adds {fine['service_pct']:g}% {word} to {who}." +
            (" That's the tip, so don't tip on top." if fine["service_applies"] else ""),
            key="service charge" if "service" in " ".join(fine["lines"]).lower() else "gratuity", amount=None,
            relevant=fine["service_applies"], pct=fine["service_pct"])
    if fine["card_fee_pct"] is not None:
        add("card fee", f"There's a {fine['card_fee_pct']:g}% card fee.", key="card", relevant=True, pct=fine["card_fee_pct"])
    if fine["cash_only"]:
        add("cash only", "Cash only.", key="cash", relevant=True)
    tops = [x for x in items if x["kind"] == "addon" and x["price"]]
    seen_top = set()
    for it in sorted(items, key=lambda x: x["id"] not in involved):
        if it["toppings_extra"] and it["section"] not in seen_top and it["kind"] == "main":
            seen_top.add(it["section"])
            pool = it["addons"] or [{"label": t["name"], "price": t["price"]} for t in tops]
            ex = max(pool, key=lambda a: a["price"]) if pool else None
            rel = any(x["section"] == it["section"] for x in items if x["id"] in involved)
            add("toppings extra", f"{it['section']}: the price is just the base; toppings and protein cost extra" +
                (f" (like {ex['label']} at {money(ex['price'], cur)})." if ex else "."), key=ex["label"] if ex else "extra",
                amount=ex["price"] if ex else None, relevant=rel, section=it["section"])
    for c in find_combos(items):
        it = c["combo"]
        add("combo costs more", f"{it['name']} is {money(it['price'], cur)}; ordering " + ", ".join(p["name"] for p in c["parts"]) +
            f" separately is {money(c['parts_sum'], cur)}" + (f" ({money(c['diff'], cur)} less)." if c["diff"] > 0 else " (same price)."),
            item=it, amount=it["price"], relevant=it["id"] in involved, parts_sum=c["parts_sum"], diff=c["diff"],
            parts=[p["name"] for p in c["parts"]])
    for it in items:
        if it["sharing"] and it["kind"] in ("main", "starter"):
            per = f" That's {money(r2(it['price'] / it['serves']), cur)} a person if {it['serves']} share." if it["price"] and it["serves"] else ""
            add("sharing size", f"{it['name']} is a sharing size (serves {it['serves_text'] or '2+'})." +
                (f" {money(it['price'], cur)} is for the table, not each." if it["price"] else "") + per,
                item=it, amount=it["price"], relevant=people >= (it["serves"] or 2), per_person=r2(it["price"] / it["serves"]) if it["price"] and it["serves"] else None)
    for it in items:
        if it["market_price"]:
            add("market price", f"{it['name']} is market price: no number on the menu, so ask before you order it.", item=it,
                relevant=False)
    for it in items:
        if it["unreadable"]:
            add("unreadable price", f"Couldn't read the price for {it['name']}; ask.", item=it, relevant=False)
    combo_ids = {t["item_id"] for t in traps if t["kind"] == "combo costs more"}
    for it in items:
        if it["pricey"] and it["id"] not in combo_ids and not re.search(r"combo|meal|deal|special", it["name"].lower()):
            add("pricey for its section", f"{it['name']} is {money(it['price'], cur)}, far above the {money(it['section_median'], cur)} typical in {it['section']}.",
                item=it, amount=it["price"], relevant=it["id"] in involved, median=it["section_median"])
    for it in items:
        paid = [a for a in it["addons"] if a["price"]]
        if paid and it["id"] in involved and not it["toppings_extra"]:
            a = max(paid, key=lambda a: a["price"])
            add("add-on", f"{it['name']}: {a['label']} is {money(a['price'], cur)} extra; the menu price doesn't include it.",
                item=it, key=a["label"], amount=a["price"], relevant=True)
    others = sorted((it for it in items if it["addons"] and it["id"] not in involved and it["kind"] == "main"),
                    key=lambda it: -max(a["price"] for a in it["addons"]))
    others = [it for it in others if not all(a["no_for"] for a in it["addons"])]
    for it in others[:1]:
        a = max((a for a in it["addons"] if not a["no_for"]), key=lambda a: a["price"])
        add("add-on", f"{it['name']}: {a['label']} adds {money(a['price'], cur)}.", item=it, key=a["label"], amount=a["price"])
    order = ["sides not included", "toppings extra", "add-on", "service charge", "card fee", "cash only", "combo costs more",
             "sharing size", "market price", "pricey for its section", "unreadable price"]
    later = ["combo costs more", "sharing size", "market price", "pricey for its section", "add-on", "unreadable price",
             "toppings extra", "sides not included", "card fee", "cash only", "service charge"]
    traps.sort(key=lambda t: (0, order.index(t["kind"])) if t["relevant"] else (1, later.index(t["kind"])))
    return traps


# ---------- the plan ----------

class Planner:
    def __init__(self, items, people, budget_total, tax, tip, cur):
        self.items, self.people, self.budget, self.tax, self.tip, self.cur = items, people, budget_total, tax, tip, cur

    def math(self, sub):
        sub = r2(sub)
        tax = r2(sub * self.tax / 100)
        tip = r2(sub * self.tip / 100)
        total = r2(sub + tax + tip)
        m = {"subtotal": sub, "tax": tax, "tip": tip, "total": total, "per_person": r2(total / self.people)}
        if self.budget is not None:
            m["budget"] = self.budget
            m["left"] = r2(self.budget - total) if total <= self.budget else 0.0
            m["over"] = r2(total - self.budget) if total > self.budget else 0.0
        return m

    def fits(self, sub):
        return self.budget is None or self.math(sub)["total"] <= self.budget + 1e-9

    def max_subtotal(self):
        if self.budget is None:
            return None
        x = Decimal(str(self.budget)) / (Decimal(1) + Decimal(str(self.tax)) / 100 + Decimal(str(self.tip)) / 100)
        sub = float(x.quantize(Decimal("0.01"), rounding=ROUND_FLOOR))
        while sub > 0 and not self.fits(sub):
            sub = r2(sub - 0.01)
        while self.fits(r2(sub + 0.01)):
            sub = r2(sub + 0.01)
        return sub

    def line(self, it, qty=1, who="each"):
        return {"item_id": it["id"], "name": it["name"], "qty": qty, "price": it["price"], "line_total": r2(it["price"] * qty),
                "kind": it["kind"], "size": it["sizes"][0]["label"] if it["sizes"] else None, "status": it["status"],
                "choose": it["choose"], "for": who}

    def option(self, lines, label):
        sub = sum(l["line_total"] for l in lines)
        m = self.math(sub)
        return {"label": label, "name": lines[0]["name"], "item_id": lines[0]["item_id"], "lines": lines, "math": m,
                "over_budget": bool(self.budget is not None and m["total"] > self.budget + 1e-9)}


def key(it):
    med = it.get("section_median") or it["price"] or 0
    return (it["rank"], -it["score"], abs((it["price"] or 0) - med), it["price"] or 0)


def eligible(items, kinds, people=1):
    out = []
    for it in items:
        if it["kind"] not in kinds or it["status"] == "NO" or it["price"] is None or it["market_price"]:
            continue
        if it["sharing"] and people < (it["serves"] or 2):
            continue
        if it["kind"] == "drink" and it["alcohol"]:
            continue
        out.append(it)
    return sorted(out, key=key)


DEFAULT_ALLERGY_Q = "I have a {term} allergy. Is there any {term} in the {item}?"


def allergy_flagged(it):
    """How many of their allergies this dish shows a warning sign for (chili oil, satay, 'fried'...)."""
    return sum(1 for v in it["diet"].values() if v.get("allergy") and v["status"] == "ASK" and v["trigger"])


def prefer_unflagged(items):
    """With an allergy, keep only the dishes with the fewest allergy warning signs (none, whenever one exists)."""
    if not items:
        return items
    low = min(allergy_flagged(it) for it in items)
    return [it for it in items if allergy_flagged(it) == low]


def plan(text, budget=None, people=1, total_budget=False, tax=None, tip=None, diets=None, exclude=(), want=(), cleared=(),
         allergy_who=None, request=None):
    if people < 1 or people > 30:
        raise MenuError("people must be between 1 and 30")
    if budget is not None and budget <= 0:
        raise MenuError("the budget has to be more than 0")
    menu = parse_menu(text)
    diet_objs = parse_diets(diets) if diets else []
    who = (allergy_who or "").strip() or detect_allergy_who(request)
    for d in diet_objs:
        if d["allergy"]:
            d["question"] = allergy_voice(d.get("question") or DEFAULT_ALLERGY_Q, who)
    items, _ = enrich(menu, diet_objs, exclude, want, cleared)
    cur = menu["currency"]
    fine = parse_fine(menu["fine_print"], people)
    notes = []
    tax_pct = DEFAULT_TAX if tax is None else float(tax)
    if tax is None and fine["tax_included"]:
        tax_pct = 0.0
        notes.append("The menu says prices include tax, so tax is 0 here.")
    tip_pct = DEFAULT_TIP if tip is None else float(tip)
    tip_note = None
    if fine["service_pct"] is not None and fine["service_applies"]:
        tip_pct = fine["service_pct"]
        tip_note = f"The menu adds a {fine['service_pct']:g}% service charge, so that's used as the tip."
        notes.append(tip_note)
    budget_total = None
    if budget is not None:
        budget_total = r2(budget if total_budget else budget * people)
    P = Planner(items, people, budget_total, tax_pct, tip_pct, cur)
    max_sub = P.max_subtotal()
    for d in diet_objs:
        if d.get("note"):
            notes.append(d["note"])

    has_allergy = any(d["allergy"] for d in diet_objs)
    clean = prefer_unflagged if has_allergy else (lambda xs: xs)
    mains = clean(eligible(items, {"main"}, people))
    fallback = None
    if not mains:
        mains = clean(eligible(items, {"starter", "side"}, people))
        fallback = "No main dish fits, so this is built from starters and sides." if mains else None
        if fallback:
            notes.append(fallback)
    pick, chosen, over = None, [], False
    if mains:
        cheapest_p = min(m["price"] for m in mains)
        for slot in range(people):
            left_slots = people - slot - 1
            sub = sum(c["price"] for c in chosen)
            choice = None
            for allow_repeat in (False, True):
                for it in mains:
                    if not allow_repeat and it in chosen:
                        continue
                    if P.fits(sub + it["price"] + left_slots * cheapest_p):
                        choice = it
                        break
                if choice:
                    break
            if not choice:
                break
            chosen.append(choice)
        if len(chosen) < people:
            cheapest = min(mains, key=lambda m: (m["price"], m["rank"]))
            chosen, over = [cheapest] * people, True
        lines = []
        for it in chosen:
            ex = next((l for l in lines if l["item_id"] == it["id"]), None)
            if ex:
                ex["qty"] += 1
                ex["line_total"] = r2(ex["price"] * ex["qty"])
            else:
                lines.append(P.line(it))
        sub = sum(l["line_total"] for l in lines)
        need_side = any(it["sides_not_included"] for it in chosen)
        extra = None
        if not over and not fallback:
            room = (max_sub - sub) if max_sub is not None else None
            if people == 1:
                if need_side:
                    extra = next((s for s in clean(eligible(items, {"side"})) if room is None or s["price"] <= room + 1e-9), None)
                elif room is not None and not any(d["allergy"] for d in diet_objs):
                    drinks = [d for d in eligible(items, {"drink"}) if d["rank"] == 0 and d["price"] * 2 <= room + 1e-9]
                    med = statistics.median([d["price"] for d in items if d["kind"] == "drink" and d["price"]] or [0])
                    drinks.sort(key=lambda d: (-d["score"], abs(d["price"] - med), d["price"]))
                    extra = drinks[0] if drinks else None
            else:
                pool = clean(eligible(items, {"side"} if need_side else {"starter"}, people)) or clean(eligible(items, {"side", "starter"}, people))
                extra = next((s for s in pool if room is None and need_side or room is not None and (s["price"] * (1 if need_side else 2) <= room + 1e-9)), None)
        if extra:
            lines.append(P.line(extra, 1, "each" if people == 1 else "table"))
        pick = P.option(lines, "pick")
        pick["over_budget"] = pick["over_budget"] or over
        pick["why"] = pick_reasons(chosen[0], pick, extra, need_side, cur)

    # backups
    backups, cheapest_opt, splurge_opt = [], None, None
    if pick:
        main_ids = {l["item_id"] for l in pick["lines"] if l["kind"] in ("main",) or fallback}
        main_price = max(l["price"] for l in pick["lines"] if l["item_id"] in main_ids)
        best_rank = min(m["rank"] for m in mains)
        cands = sorted((m for m in mains if m["rank"] == best_rank and m["id"] not in main_ids), key=lambda m: (m["price"], -m["score"]))
        if cands and cands[0]["price"] < main_price:
            cheapest_opt = P.option([P.line(cands[0], people)], "cheaper")
        ups = [m for m in mains if m["price"] > main_price and m["id"] not in main_ids]
        fit_ups = [m for m in ups if P.fits(m["price"] * people)]
        if fit_ups:
            s = sorted(fit_ups, key=lambda m: (-m["score"], m["rank"], -m["price"]))[0]
            splurge_opt = P.option([P.line(s, people)], "splurge")
        elif ups:
            s = sorted(ups, key=lambda m: (-m["score"], m["price"]))[0]
            splurge_opt = P.option([P.line(s, people)], "splurge")
        used = set(main_ids)
        for o in (cheapest_opt, splurge_opt):
            if o and o["item_id"] not in used:
                backups.append(o)
                used.add(o["item_id"])
        for m in mains:
            if len(backups) >= 2:
                break
            if m["id"] in used or not P.fits(m["price"] * people):
                continue
            backups.append(P.option([P.line(m, people)], "also good"))
            used.add(m["id"])
        if not fallback:
            for m in clean(eligible(items, {"starter"}, people)):
                if len(backups) >= 2:
                    break
                if m["id"] not in used and P.fits(m["price"] * people):
                    backups.append(P.option([P.line(m, people)], "lighter"))
                    used.add(m["id"])
        backups = backups[:2]

    pick_ids = [l["item_id"] for l in pick["lines"]] if pick else []
    backup_ids = [b["item_id"] for b in backups]
    traps = build_traps(items, fine, pick_ids, backup_ids, people, cur, tip_note)
    ask = ask_list(items, diet_objs, pick, backups, fine)
    warnings = []
    priced = [it for it in items if it["price"] is not None]
    if len(priced) < 4:
        warnings.append(f"Only {len(priced)} dishes with prices were found. Check the transcription.")
    unread = [it["name"] for it in items if it["unreadable"]]
    if unread:
        warnings.append("Prices couldn't be read for: " + ", ".join(unread))
    if menu["legend"]:
        notes.append("Menu key (applies to the whole menu, not one dish): " + "; ".join(menu["legend"]))
    kids = [it["name"] for it in items if it["kind"] == "kids"]
    if kids:
        notes.append("Kids' menu dishes were left out of the picks.")
    counts = {k: sum(1 for it in items if it["status"] == k) for k in ("SAFE", "ASK", "NO")}
    public_items = []
    for it in items:
        d = {k: v for k, v in it.items() if k not in ("scan", "raw_low", "choices")}
        public_items.append(d)
    return {
        "restaurant": menu["restaurant"], "currency": cur, "format": menu["format"],
        "settings": {"budget": budget, "budget_is": "total" if total_budget else "per person", "budget_total": budget_total,
                     "people": people, "tax_pct": tax_pct, "tip_pct": tip_pct, "tip_on": "pre-tax subtotal", "tip_note": tip_note,
                     "diets": [{"key": d["key"], "label": d["label"], "term": d["term"], "allergy": d["allergy"]} for d in diet_objs],
                     "exclude": list(exclude), "want": list(want), "cleared": list(cleared), "allergy_who": who or None},
        "max_subtotal": max_sub, "max_subtotal_per_person": r2(max_sub / people) if max_sub is not None else None,
        "sections": [{"name": s["name"], "kind": s["kind"], "note": s["note"] or None, "items": len(s["items"]), "median": s["median"]}
                     for s in menu["sections"]],
        "items": public_items, "status_counts": counts,
        "pick": pick, "cheapest": cheapest_opt, "splurge": splurge_opt, "backups": backups,
        "nothing_fits": pick is None,
        "traps": traps, "ask_server": ask, "fine_print": fine, "legend": menu["legend"], "notes": notes, "warnings": warnings,
    }


def pick_reasons(it, pick, extra, need_side, cur):
    why = []
    tag = next((t for t in it["tags"] if re.search(r"[a-z]{3}", t.lower()) and any_hit(WORDS["popular"] + WORDS["signature"], t.lower(), negation=False)), None)
    if tag:
        why.append(f"marked '{tag}' on the menu")
    elif it["signature"]:
        why.append("a house specialty")
    elif it["popular"]:
        why.append("a menu favorite")
    else:
        why.append("a solid main priced near the middle of its section")
    if it["rank"] == 0 and it["diet"]:
        why.append("fits every diet with nothing to check")
    elif it["status"] == "ASK" and all(v["status"] != "ASK" or not v["trigger"] for v in it["diet"].values()):
        why.append("fewest warning signs, but it still needs a word with the server")
    elif it["status"] == "ASK":
        why.append("fits if the server confirms one thing")
    if it["includes_sides"]:
        why.append("comes with sides")
    if extra and need_side:
        why.append(f"sides aren't included, so it adds {extra['name']}")
    elif extra:
        why.append(f"there's room for {extra['name']}")
    if it["choose"]:
        why.append(f"get it with {it['choose']}")
    if pick["math"].get("budget") is not None:
        if pick["over_budget"]:
            why.append(f"nothing fits the budget; this is the cheapest, {money(pick['math']['over'], cur)} over")
        else:
            why.append(f"leaves {money(pick['math']['left'], cur)} of the budget")
    return why


def ask_list(items, diets, pick, backups, fine):
    out = []
    if not pick:
        return out
    byid = {it["id"]: it for it in items}
    main_line = pick["lines"][0]
    main = byid[main_line["item_id"]]
    names = [l["name"] for l in pick["lines"]]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    for d in diets:
        if d["allergy"] or d.get("always_ask"):
            tmpl = d.get("question") or DEFAULT_ALLERGY_Q
            out.append({"q": tmpl.format(item=joined, term=d["term"]), "keys": [d["term"]], "required": True, "why": d["label"],
                        "allergy": d["allergy"]})
    for l in pick["lines"]:
        it = byid[l["item_id"]]
        for d in diets:
            if d["allergy"] or d.get("always_ask"):
                continue
            ev = it["diet"][d["key"]]
            if ev["status"] == "ASK":
                for q in ev["questions"][:2]:
                    if not any(q == o["q"] for o in out):
                        keys = [w for w in ev["why"] if not w.startswith("re:") and len(w) < 25] or [d["term"]]
                        out.append({"q": q, "keys": keys, "required": True, "why": d["label"], "allergy": False})
    if not out:
        other = backups[0]["name"] if backups else None
        if other:
            out.append({"q": f"Which do you like better here, the {main['name']} or the {other}?", "keys": [], "required": False,
                        "why": "a tie-breaker", "allergy": False})
    req = [o for o in out if o["required"]]
    opt = [o for o in out if not o["required"]]
    keep = [o for o in req if o["allergy"]] + [o for o in req if not o["allergy"]][:3] + opt[:1]
    return keep


# ---------- digest ----------

def digest(p):
    cur = p["currency"]
    s = p["settings"]
    L = []
    n = len(p["items"])
    L.append(f"{p['restaurant'] or 'Menu'}: {n} dishes in {len(p['sections'])} sections ({p['format']}, {cur}).")
    diet = ", ".join(d["label"] for d in s["diets"]) or "none"
    b = (f"budget {money(s['budget_total'], cur)}" + (f" ({money(s['budget'], cur)} each)" if s['people'] > 1 and s['budget_is'] == 'per person' else "")
         if s["budget_total"] is not None else "no budget")
    L.append(f"Diet: {diet}. {s['people']} {'person' if s['people'] == 1 else 'people'}, {b}. Tax {s['tax_pct']:g}%, tip {s['tip_pct']:g}% on the pre-tax subtotal.")
    if p["max_subtotal"] is not None:
        L.append(f"Most food you can order: {money(p['max_subtotal'], cur)} before tax and tip.")
    c = p["status_counts"]
    if s["diets"]:
        L.append(f"Diet check: {c['SAFE']} SAFE, {c['ASK']} ASK, {c['NO']} NO.")

    def opt(o):
        parts = " + ".join(f"{l['qty']}x {l['name']} {money(l['price'], cur)}" if l["qty"] > 1 else f"{l['name']} {money(l['price'], cur)}" for l in o["lines"])
        m = o["math"]
        tail = f" (over by {money(m['over'], cur)})" if m.get("over") else (f" ({money(m['left'], cur)} left)" if m.get("budget") is not None else "")
        return f"{parts} -> subtotal {money(m['subtotal'], cur)}, tax {money(m['tax'], cur)}, tip {money(m['tip'], cur)}, total {money(m['total'], cur)}{tail}"

    if p["pick"]:
        L.append("PICK: " + opt(p["pick"]))
        L.append("  why: " + "; ".join(p["pick"]["why"]))
    else:
        L.append("PICK: nothing on this menu fits the diet.")
    for b in p["backups"]:
        L.append(f"{b['label'].upper()}: " + opt(b))
    L.append(f"TRAPS ({len(p['traps'])}):")
    for t in p["traps"][:6]:
        L.append(f"  - {t['kind']}{' *' if t['relevant'] else ''}: {t['detail']}")
    if p["ask_server"]:
        L.append("ASK THE SERVER:")
        for q in p["ask_server"]:
            L.append(f"  - {q['q']}{'' if q['required'] else ' (optional)'}")
    for x in p["notes"] + p["warnings"]:
        L.append(f"  ! {x}")
    return "\n".join(L)


# ---------- export: what to say to the server ----------

def diet_confirm_q(d, joined):
    """A plain confirming question for a diet the plan raised no question about. Always a question, never a claim."""
    if d["key"] == "halal":
        return f"Is the {joined} halal?"
    if d["key"] == "low-spice":
        return f"How spicy is the {joined}, and can it be made mild?"
    return f"Can you confirm there's no {d['term']} in the {joined}?"


def order_txt(p):
    """Plain lines to read to the server: questions first (if any allergy or diet was given), then the order with prices,
    then the expected total after tax and tip exactly as the plan computed it. It never says a dish is free of anything."""
    cur, s = p["currency"], p["settings"]
    L = [f"ORDER SCRIPT: {p['restaurant'] or 'this restaurant'}"]
    who = f"{s['people']} {'person' if s['people'] == 1 else 'people'}"
    diets = ", ".join(d["label"] for d in s["diets"])
    budget = f"budget {money(s['budget_total'], cur)} all in" if s["budget_total"] is not None else "no budget given"
    L.append(f"For {who}" + (f", {diets}" if diets else "") + f", {budget}.")
    L.append("")
    pick = p["pick"]
    if not pick:
        L.append("1. ASK THE SERVER:")
        L.append("   Nothing on this menu fits the diet as written.")
        L.append(f'   - "Is there anything the kitchen can make that works for {diets or "me"}?"')
        L.append("")
        return "\n".join(L) + "\n"
    if s["diets"]:
        qs = [q for q in p["ask_server"] if q["required"]]
        names = [l["name"] for l in pick["lines"]]
        joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
        covered = {q["why"] for q in qs}
        extra = [diet_confirm_q(d, joined) for d in s["diets"] if d["label"] not in covered and not d["allergy"]]
        L.append("1. BEFORE YOU ORDER, ASK:")
        if any(d["allergy"] for d in s["diets"]):
            L.append("   Tell the server about the allergy first, then ask:")
        for q in qs:
            L.append(f'   - "{q["q"]}"')
        for q in extra:
            L.append(f'   - "{q}"')
        L.append("   Order only if the answers are what you need. Only the kitchen can confirm what's in a dish.")
        L.append("")
        step = 2
    else:
        step = 1
    L.append(f"{step}. THEN ORDER:")
    for l in pick["lines"]:
        size = f" ({l['size']})" if l.get("size") else ""
        choose = f", with {l['choose']}" if l.get("choose") else ""
        table = " for the table" if l.get("for") == "table" and s["people"] > 1 else ""
        if l["qty"] > 1:
            L.append(f'   - "{l["qty"]} of the {l["name"]}{size}{choose}, please." ({money(l["price"], cur)} each = {money(l["line_total"], cur)})')
        else:
            L.append(f'   - "The {l["name"]}{size}{choose}{table}, please." ({money(l["price"], cur)})')
    L.append("")
    m = pick["math"]
    L.append(f"{step + 1}. EXPECTED TOTAL:")
    L.append(f"   Subtotal {money(m['subtotal'], cur)} + tax {money(m['tax'], cur)} ({s['tax_pct']:g}%) + tip {money(m['tip'], cur)} "
             f"({s['tip_pct']:g}% on the pre-tax subtotal) = {money(m['total'], cur)}")
    if s["people"] > 1:
        L.append(f"   That's {money(m['per_person'], cur)} per person.")
    if m.get("budget") is not None:
        L.append(f"   Over the budget by {money(m['over'], cur)}." if pick["over_budget"] else f"   {money(m['left'], cur)} left of the budget.")
    if s.get("tip_note"):
        L.append(f"   {s['tip_note']} Don't tip on top of it.")
    if p["backups"]:
        L.append("")
        L.append(f"{step + 2}. IF THEY'RE OUT OF IT:")
        for b in p["backups"]:
            bl = b["lines"][0]
            q = f"{bl['qty']} of the " if bl["qty"] > 1 else "the "
            L.append(f'   - "{q[0].upper() + q[1:]}{bl["name"]} instead." ({b["label"]}, total {money(b["math"]["total"], cur)})')
        if any(d["allergy"] for d in s["diets"]):
            L.append("   Ask the same allergy question about a backup before you switch.")
    L.append("")
    L.append("Prices are as printed on the menu; the check can differ. Tax and tip are estimates.")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("menu", nargs="?", help="menu text file (- for stdin)")
    ap.add_argument("--budget", type=float, help="budget per person, including tax and tip (use --total-budget for the whole table)")
    ap.add_argument("--total-budget", nargs="?", const=True, default=None, metavar="AMOUNT",
                    help="the budget is for the whole table: '--total-budget 60', or '--budget 60 --total-budget'")
    ap.add_argument("--people", type=int, default=1)
    ap.add_argument("--tax", type=float, help=f"sales tax percent (default {DEFAULT_TAX:g})")
    ap.add_argument("--tip", type=float, help=f"tip percent on the pre-tax subtotal (default {DEFAULT_TIP:g}; 0 for counter service)")
    ap.add_argument("--diet", action="append", default=[], help="vegetarian, vegan, gluten-free, peanut allergy, no pork, halal, not spicy, 'no cilantro'... (repeat or comma-separate)")
    ap.add_argument("--exclude", default="", help="comma list of words to leave out (dishes they don't want)")
    ap.add_argument("--want", default="", help="comma list of words to lean toward (tacos, noodles, something light)")
    ap.add_argument("--cleared", default="", help="comma list of ASK words the server already cleared (not for allergies)")
    ap.add_argument("--allergy-who", default=None, help="whose allergy it is, if not the person asking ('my friend', 'my kid', 'Sam')")
    ap.add_argument("--request", default=None, help="their message, to spot 'my friend has a peanut allergy' (used if --allergy-who isn't given)")
    ap.add_argument("--out", default=".menu/plan.json")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args(argv)
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()]
    total = False
    if a.total_budget is not None:
        total = True
        if a.total_budget is not True:
            try:
                amt = float(str(a.total_budget).replace("$", "").replace(",", ""))
            except ValueError:
                print(f"error: --total-budget takes an amount like 60 (or nothing, with --budget); got '{a.total_budget}'", file=sys.stderr)
                return 2
            if a.budget is not None and abs(a.budget - amt) > 1e-9:
                print("error: give the table's budget once: '--total-budget 60' or '--budget 60 --total-budget'", file=sys.stderr)
                return 2
            a.budget = amt
        elif a.budget is None:
            print("error: --total-budget needs an amount: '--total-budget 60' (or '--budget 60 --total-budget')", file=sys.stderr)
            return 2
    try:
        if a.demo or not a.menu:
            path = SAMPLES / "taco-comet-diner.txt"
            if a.demo or a.budget is None:
                a.budget = 25.0 if a.budget is None else a.budget
                a.diet = a.diet or ["vegetarian"]
        else:
            path = Path(a.menu)
        text = sys.stdin.read() if str(path) == "-" else path.read_text(encoding="utf-8-sig")
        p = plan(text, a.budget, a.people, total, a.tax, a.tip, a.diet, split(a.exclude), split(a.want), split(a.cleared),
                 allergy_who=a.allergy_who, request=a.request)
    except FileNotFoundError:
        print(f"error: no file at {a.menu}", file=sys.stderr)
        return 2
    except MenuError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(p, indent=1, ensure_ascii=False), encoding="utf-8")
    export = out.parent / "order.txt"
    export.write_text(order_txt(p), encoding="utf-8")
    print(digest(p))
    print(f"Saved {out}")
    print(f"Export: {export}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

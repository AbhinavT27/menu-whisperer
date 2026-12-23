#!/usr/bin/env python3
"""Check a Menu Whisperer reply against the plan before it's sent.

Usage: python3 scripts/check_menu.py reply.md [--plan .menu/plan.json]
Exit 0 = pass, 1 = problems (printed one per line).

Checks: the five sections in order; the pick and backups are named; the math shows the plan's subtotal,
tax, tip and total; every price is on the menu or computed in the plan (or a simple sum, difference or
multiple of those); the total is inside the budget unless the reply says it's over; the top traps are
mentioned; every allergy gets a question for the server and a "tell your server"; nothing is called safe
for an allergy; no halal/kosher certification claims; no dishes that aren't on the menu; no price quoted
for a market-price or unreadable dish; short enough to read on a phone (at most MAX_WORDS words, the same
limit as SKILL.md; a "CHECKER:" line, if present, doesn't count).
"""
import argparse
import itertools
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

SECTIONS = ["🍽", "💸", "🪤", "🙋", "🔁"]
NAMES = {"🍽": "Order this", "💸": "The math", "🪤": "Traps", "🙋": "Ask your server", "🔁": "Backups"}
MAX_WORDS, MAX_LINE_WORDS = 180, 45  # MAX_WORDS must match "at most 180 words" in SKILL.md
BOLD_OK = {"total", "budget", "cheaper", "splurge", "over", "under", "tip", "tax", "subtotal", "lighter", "also good", "order this",
           "the math", "traps", "ask your server", "backups", "or", "and", "each", "for the table", "all in", "nothing", "skip"}


def split_sections(text):
    idx = {}
    for e in SECTIONS:
        m = re.search(rf"^[#>*_\s]*{re.escape(e)}", text, re.M)
        if m:
            idx[e] = m.start()
    order = sorted(idx.items(), key=lambda kv: kv[1])
    out = {}
    for i, (e, start) in enumerate(order):
        end = order[i + 1][1] if i + 1 < len(order) else len(text)
        out[e] = text[start:end]
    return out, [e for e, _ in order]


def norm(s):
    s = re.sub(r"\([^)]*\)", " ", s.lower().replace("&", " and ").replace("’", "'"))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", s)).strip()


def mentions(block, name):
    nb, nn = norm(block), norm(name)
    if not nn:
        return True
    if nn in nb:
        return True
    toks = [t for t in nn.split() if len(t) > 2 and t not in ("and", "the", "with")]
    return bool(toks) and all(re.search(rf"\b{re.escape(t)}", nb) for t in toks[:3])


def money_rx(cur):
    c = re.escape(cur)
    return re.compile(rf"{c}\s?(\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?|\d+(?:\.\d{{1,2}})?)(?![\d])")


BARE_DEC = re.compile(r"(?<![\w$€£¥.,])(\d{1,3}\.\d{2})(?![\d%])")


def amounts(text, cur):
    out = [float(m.group(1).replace(",", "")) for m in money_rx(cur).finditer(text)]
    stripped = money_rx(cur).sub(" ", text)
    out += [float(m.group(1)) for m in BARE_DEC.finditer(stripped)]
    return out


def options(plan):
    out = [plan.get("pick"), plan.get("cheapest"), plan.get("splurge")] + list(plan.get("backups") or [])
    return [o for o in out if o]


def allowed_amounts(plan):
    base = set()
    for it in plan["items"]:
        if it.get("price") is not None:
            base.add(it["price"])
        for z in it.get("sizes") or []:
            if z.get("price") is not None:
                base.add(z["price"])
        for a in it.get("addons") or []:
            if a.get("price") is not None:
                base.add(a["price"])
    s = plan["settings"]
    for v in (s.get("budget"), s.get("budget_total"), plan.get("max_subtotal"), plan.get("max_subtotal_per_person")):
        if v is not None:
            base.add(v)
    computed = set()
    for o in options(plan):
        computed |= {v for v in o["math"].values() if isinstance(v, (int, float))}
        for l in o["lines"]:
            computed |= {l["price"], l["line_total"]}
    for t in plan.get("traps") or []:
        for k in ("amount", "parts_sum", "diff", "per_person", "median"):
            if isinstance(t.get(k), (int, float)):
                computed.add(t[k])
    base = {round(x, 2) for x in base if x is not None}
    computed = {round(x, 2) for x in computed if x is not None}
    extra = set()
    for a in base | computed:
        for k in range(2, 9):
            extra.add(round(a * k, 2))
    # simple arithmetic on the plan's own numbers ("$8.49 to spare", "$0.50 more")
    for a, b in itertools.combinations_with_replacement(sorted(computed), 2):
        extra.add(round(a + b, 2))
        extra.add(round(abs(a - b), 2))
    # a dish from the order or a backup plus one menu price ("add guac for $5.00: $14.00")
    picked = {round(l["price"], 2) for o in options(plan) for l in o["lines"]}
    for a in picked:
        for b in base:
            extra.add(round(a + b, 2))
    return base | computed | extra


def allowed_pcts(plan):
    s = plan["settings"]
    ok = {round(s["tax_pct"], 2), round(s["tip_pct"], 2), 100.0}
    fp = plan.get("fine_print") or {}
    for k in ("service_pct", "card_fee_pct"):
        if fp.get(k) is not None:
            ok.add(round(fp[k], 2))
    for l in fp.get("lines") or []:
        ok |= {round(float(x), 2) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", l)}
    if s["tip_pct"] != 18.0:
        ok.add(18.0)
    return ok


def safe_claim_rx(plan):
    terms = []
    for d in plan["settings"]["diets"]:
        if d["allergy"]:
            terms.append(re.escape(d["term"]))
            if d["key"] == "nut":
                terms += ["peanut", "tree[- ]nut"]
            if d["key"] == "celiac":
                terms.append("gluten")
    if not terms:
        return None
    t = "|".join(terms)
    return re.compile(rf"\b(?:{t})[- ]free\b|\b(?:{t})[- ]safe\b|\ballerg\w*[- ](?:safe|friendly)\b|\bsafe (?:for|with) (?:your |a |the |an )?"
                      rf"(?:\w+ )?(?:allerg|{t})|\bno (?:{t})s? in (?:it|this|there|that)\b|\bwon'?t (?:trigger|set off|bother)\b|"
                      rf"\bsafe to eat\b|\byou'?ll be (?:fine|ok|okay)\b|\b(?:it'?s|it is|this is|that'?s) (?:totally |completely )?safe\b|"
                      rf"\bdoesn'?t (?:have|contain) (?:any )?(?:{t})", re.I)


CERT = re.compile(r"\b(?:certified|is|it'?s|it is|they'?re|are|fully|100%|totally|definitely)\s+(?:halal|kosher)\b", re.I)
TELL = re.compile(r"\b(?:tell|let|warn|remind|mention (?:it )?to)\s+(?:your |the )?(?:server|waiter|waitress|staff|kitchen)|"
                  r"\b(?:server|waiter|kitchen)\s+(?:know|about)", re.I)


CHECKER_LINE = re.compile(r"^\W*CHECKER:", re.I)
SAVED_LINE = re.compile(r"^\W*\U0001F4CE")  # the closing "📎 Saved: .menu/order.txt ..." line doesn't count toward the word limit


def word_count(text):
    """Words a person reads: tokens with a letter or digit. Skips a 'CHECKER:' line, the 📎 export line and bare markup like '-' or '**🍽️'."""
    body = "\n".join(l for l in text.splitlines() if not CHECKER_LINE.match(l) and not SAVED_LINE.match(l))
    return sum(1 for t in re.findall(r"\S+", body) if re.search(r"[A-Za-z0-9]", t))


def check(text, plan):
    probs = []
    cur = plan.get("currency") or "$"
    secs, order = split_sections(text)
    for e in SECTIONS:
        if e not in secs:
            probs.append(f"missing section {e} {NAMES[e]}")
    present = [e for e in order if e in SECTIONS]
    if present != [e for e in SECTIONS if e in present]:
        probs.append("sections are out of order: " + " ".join(present))

    pick = plan.get("pick")
    order_blk = secs.get("🍽", "")
    if pick:
        for l in pick["lines"]:
            if not mentions(order_blk, l["name"]):
                probs.append(f"🍽 doesn't name '{l['name']}' from the plan's pick")
    elif not re.search(r"nothing|no dish|none|can'?t find|doesn'?t have|no (?:main|good) option", order_blk, re.I):
        probs.append("🍽 should say plainly that nothing on the menu fits")

    math_blk = secs.get("💸", "")
    budget = plan["settings"].get("budget_total")
    if pick:
        m = pick["math"]
        have = amounts(math_blk, cur)
        need = [("subtotal", m["subtotal"]), ("total", m["total"])]
        if m["tax"]:
            need.append(("tax", m["tax"]))
        if m["tip"]:
            need.append(("tip", m["tip"]))
        if budget is not None:
            need.append(("budget", budget))
        for label, v in need:
            if not any(abs(v - h) <= 0.011 for h in have):
                probs.append(f"💸 doesn't show the {label} ({cur}{v:,.2f})")
        if pick.get("over_budget") and not re.search(r"\bover\b", math_blk + order_blk, re.I):
            probs.append("the pick is over budget; say so ('over by ...')")
        if budget is not None:
            for h in have:
                if h > budget + 0.011 and abs(h - m["total"]) <= 0.011 and not re.search(r"\bover\b", math_blk, re.I):
                    probs.append(f"💸 total {cur}{h:,.2f} is over the {cur}{budget:,.2f} budget but doesn't say so")

    trap_blk = secs.get("🪤", "")
    traps = plan.get("traps") or []
    if traps:
        for t in traps[:2]:
            keys = [t["key"]] + (["gratuity", "service"] if t["kind"] == "service charge" else []) + ([t["item"]] if t.get("item") else [])
            if t["kind"] in ("sides not included",):
                keys += ["side", "sides", "a la carte"]
            if t["kind"] == "toppings extra":
                keys += ["topping", "toppings", "protein", "base"]
            if not any(mentions(trap_blk, k) for k in keys if k):
                probs.append(f"🪤 misses the trap: {t['detail']}")
    elif trap_blk and not re.search(r"\bno\b|\bnone\b|nothing|clean|honest", trap_blk, re.I):
        probs.append("🪤 should say there are no traps when the plan found none")

    ask_blk = secs.get("🙋", "")
    allergies = [d for d in plan["settings"]["diets"] if d["allergy"]]
    for d in allergies:
        terms = [d["term"]] + (["gluten", "celiac"] if d["key"] == "celiac" else []) + (["nut"] if d["key"] in ("peanut", "tree-nut") else [])
        if not any(t.lower() in ask_blk.lower() for t in terms) or "?" not in ask_blk:
            probs.append(f"🙋 needs a question for the server about the {d['label']}")
    for q in plan.get("ask_server") or []:
        if q["required"] and not q.get("allergy") and q["keys"]:
            if not any(k.lower() in ask_blk.lower() for k in q["keys"]):
                probs.append(f"🙋 misses the question: {q['q']}")
    if allergies and not TELL.search(text):
        probs.append("with an allergy, say to tell the server (the menu can't promise anything)")

    back_blk = secs.get("🔁", "")
    for b in plan.get("backups") or []:
        if not mentions(back_blk, b["name"]):
            probs.append(f"🔁 doesn't name the backup '{b['name']}'")

    ok_amounts = allowed_amounts(plan)
    bad = sorted({a for a in amounts(text, cur) if not any(abs(a - x) <= 0.011 for x in ok_amounts)})
    for a in bad:
        probs.append(f"{cur}{a:,.2f} isn't a menu price or a total from the plan")
    ok_p = allowed_pcts(plan)
    for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s?%", text):
        if round(float(m.group(1)), 2) not in ok_p:
            probs.append(f"'{m.group(0)}' isn't the plan's tax, tip or a percent from the menu")

    rx = safe_claim_rx(plan)
    if rx:
        for l in text.replace(ask_blk, "").splitlines():
            if "?" in l:
                continue
            m = rx.search(l)
            if m:
                probs.append(f"don't call anything safe for an allergy from the menu: '{m.group(0)}'")
                break
    for l in text.splitlines():
        if "?" not in l and CERT.search(l) and not re.search(r"\b(?:not|isn'?t|aren'?t|can'?t|don'?t|no way)\b", l, re.I):
            probs.append("don't claim a dish is halal or kosher; only the restaurant can say that")
            break

    names = [it["name"] for it in plan["items"]] + [a["label"] for it in plan["items"] for a in it.get("addons") or []]
    by_norm = {norm(it["name"]): it for it in plan["items"]}
    for e in ("🍽", "🔁"):
        for b in re.findall(r"\*\*([^*\n]{2,60})\*\*", secs.get(e, "")):
            nb = norm(re.sub(rf"{re.escape(cur)}\s?[\d.,]+", "", b)).strip()
            if not nb or nb in BOLD_OK or re.fullmatch(r"[\d .,x]+", nb) or any(c in b for c in SECTIONS):
                continue
            if not any(mentions(b, n) or (norm(n) and norm(n) in nb) or SequenceMatcher(None, nb, norm(n)).ratio() >= 0.8 for n in names):
                probs.append(f"'{b}' isn't on the menu")
            elif e == "🍽":
                hit = by_norm.get(nb) or next((it for it in plan["items"] if norm(it["name"]) and norm(it["name"]) in nb), None)
                if hit and hit.get("status") == "NO" and not re.search(r"\b(?:skip|avoid|not|no)\b", order_blk, re.I):
                    probs.append(f"🍽 recommends '{hit['name']}', which doesn't fit their diet")
    priced = [it["name"] for it in plan["items"] if it.get("price") is not None]
    for it in plan["items"]:
        if it.get("market_price") or it.get("unreadable"):
            for l in text.splitlines():
                if mentions(l, it["name"]) and amounts(l, cur) and not any(mentions(l, n) for n in priced if n != it["name"]):
                    probs.append(f"don't quote a price for '{it['name']}'; the menu doesn't give one")
                    break

    words = word_count(text)
    if words > MAX_WORDS:
        probs.append(f"reply is {words} words; keep it to {MAX_WORDS} or fewer so it reads on a phone")
    for l in text.splitlines():
        if len(l.split()) > MAX_LINE_WORDS and not CHECKER_LINE.match(l):
            probs.append(f"a line runs {len(l.split())} words; break it up for a phone")
            break
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("reply")
    ap.add_argument("--plan", default=".menu/plan.json")
    a = ap.parse_args(argv)
    text = Path(a.reply).read_text(encoding="utf-8")
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    probs = check(text, plan)
    if probs:
        print("\n".join(probs))
        return 1
    print(f"OK: {len(plan['items'])} dishes, every price and total accounted for")
    return 0


if __name__ == "__main__":
    sys.exit(main())

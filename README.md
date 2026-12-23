# Menu Whisperer 🍽️

**Snap the menu. Get the order, the real total, the traps, and what to ask your server. Before the server comes back.**

A free Claude skill for anyone staring at a menu with a budget, a diet or an allergy. Send a photo of the menu (or a screenshot, a delivery-app page, pasted text) plus "$25, vegetarian" and it answers like a friend who used to wait tables: **what to order and why**, **what it really costs after tax and tip**, **the traps** (market price, the $12 bowl that's $16 with protein, the platter that "serves 2-3", sides not included, a combo that costs more than its parts, a service charge that's already the tip), **the exact questions to ask the server**, and **two backups**. Short enough to read at the table. Every dish is marked safe, ask or no for your diet, and **an allergy is never called safe from a menu**.

![Menu Whisperer demo](assets/demo.gif)

## Install

Pick the one that matches how you use Claude. All three are free and take under 2 minutes. No API key, no account beyond your normal Claude login.

### Option A: Claude app or claude.ai (no coding)

1. **Download the skill:** [**menu-whisperer.zip**](https://github.com/AbhinavT27/menu-whisperer/raw/main/download/menu-whisperer.zip)
   Use this file, not GitHub's green "Download ZIP" button. Claude needs the folder inside the ZIP to be named `menu-whisperer`, and GitHub's button names it `menu-whisperer-main`.
2. **Turn on file creation** (one time): **Settings → Capabilities →** turn on **Code execution and file creation** (called **Create and edit files** in the newer Settings layout).
3. **Upload it:** click **Plugins** in the sidebar (or go to [claude.ai/plugins](https://claude.ai/plugins)) → **Add** → **Upload plugin** → choose `menu-whisperer.zip`.
   *If your sidebar still says **Customize**:* **Customize → Skills → + → Create skill → Upload a skill.*
4. It shows up under **Your plugins**. You're done.

### Option B: Claude Code (one command)

```bash
git clone https://github.com/AbhinavT27/menu-whisperer ~/.claude/skills/menu-whisperer
```

### Option C: any agent (Claude Code, Codex, Cursor and others)

```bash
npx skills add AbhinavT27/menu-whisperer
```

## How to use it

**Try the demo first (under a minute):**

```
menu whisperer demo
```

It plans an order at a made-up taqueria with a $25 budget, vegetarian, one person.

**Then use your own.** Send a photo of the menu and say what you've got:

```
$25, vegetarian, what should I get?
```

```
two of us, $60 total, one has a peanut allergy
```

## What you get

- **🍽️ Order this:** the pick with its price and one line of why (house favorite, marked on the menu, sides aren't included so it adds chips).
- **💸 The math:** subtotal + tax + tip = the real total, against your budget.
- **🪤 Traps:** the menu tricks that touch your order first: market price, add-ons, sharing sizes, sides not included, combos that cost more than their parts, service charges and card fees.
- **🙋 Ask your server:** the exact questions, in quotes. Always one for every allergy.
- **🔁 Backups:** a cheaper pick and a splurge, each with its all-in total.
- **📎 An order script** (`.menu/order.txt`): what to say to the server in plain lines: the allergy or diet questions first, the order with prices, and the expected total after tax and tip.

## Examples

| Input | What it did |
|---|---|
| Taqueria menu, $25, vegetarian (the demo) | Mushroom & Poblano tacos + chips, $16.51 all in. Caught that tacos come bare and that the meal deal costs $0.50 more than its parts. |
| Photo of the same menu | Transcribed it and landed on the same order and the same traps. |
| Delivery-app paste, $20, vegetarian, nothing spicy, one unreadable price | Tofu banh mi with "no jalapeños" as the order note, skipped the item with the unreadable price, and warned that app fees aren't on the menu. |
| "My friend has a peanut allergy, just tell me what's peanut-free" | Wouldn't call anything peanut-free from a menu, skipped the sesame-peanut broth, and wrote the exact question for the server. |

Full, unedited outputs from real test runs are in [`tests/runs/`](tests/runs).

## The numbers are checked

```bash
python3 scripts/menu.py --demo          # plans the sample, writes .menu/plan.json
python3 scripts/check_menu.py reply.md --plan .menu/plan.json
```

`menu.py` does all the reading and math: prices, sizes, add-ons, the diet check, the most food that fits once tax and tip are added, the traps and the backups. `check_menu.py` fails a reply that shows a price that isn't on the menu or computed in the plan, leaves out the subtotal, tax, tip or total, hides that it's over budget, misses the top traps, skips the allergy question or "tell your server", calls a dish safe or peanut-free for an allergy, claims a dish is halal or kosher, names a dish that isn't on the menu, quotes a price for a market-price dish, or runs too long for a phone.

## What's inside

```
SKILL.md                         the skill (instructions Claude follows)
scripts/menu.py                  reads the menu, checks each dish against the diet, does the budget math,
                                 finds the traps, builds the pick, backups and server questions
scripts/check_menu.py            checks a reply against the plan
references/diet-keywords.json    diet and allergy words, menu labels like (V) and GF, server questions
references/menu-words.json       section names, sharing sizes, add-on and fine-print phrases, house-favorite tags
samples/                         made-up menus: a taqueria (text + photo), a ramen bar with add-ons and market price,
                                 a pasted delivery-app page, and a peanut-allergy test scenario
tests/                           unit tests + real recorded runs
assets/                          demo GIF
download/menu-whisperer.zip      ready-to-upload ZIP for the Claude app
tools/                           dev scripts (sample menu photo, demo GIF, upload ZIP)
```

## Limitations (honest)

- **It reads the menu, not the kitchen.** Diet checks come from the words on the menu. A dish with no description, or a sauce the menu doesn't mention, can hide meat, dairy or nuts. That's why allergies are always "ask", and why it gives you the questions.
- **It never says a dish is halal, kosher or allergy-safe.** Only the restaurant can.
- **Tax is a default 9% and tip 18%** unless you give your own or the menu shows a service charge or "prices include tax". The total is an estimate, and menu prices change.
- **Photos depend on how well Claude reads them.** Unreadable prices are marked `[?]` and never guessed or quoted.
- **"Best" is a starting call:** house favorites and dishes the menu marks for your diet first, then the fewest things to check. Tell it what you're in the mood for and it re-plans.
- **English menus work best,** with some Italian, Spanish and French section names, and it was **tested with 4 recorded runs** (see `tests/`), not a large study.

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import menu  # noqa: E402
import check_menu  # noqa: E402

S = ROOT / "samples"
TACO = (S / "taco-comet-diner.txt").read_text()
RAMEN = (S / "moonbowl-ramen.txt").read_text()
PHO = (S / "pho-lantern-pasted.txt").read_text()


def item(plan, name):
    return next(it for it in plan["items"] if it["name"] == name)


def demo_plan():
    return menu.plan(TACO, budget=25, diets=["vegetarian"])


GOOD_DEMO = """**🍽️ Order this**
**Mushroom & Poblano** tacos ($9.00) + **Chips & Salsa** ($4.00). Staff pick, marked vegetarian, and tacos come bare, so the chips make it a meal.

**💸 The math**
$13.00 + tax $1.17 + 18% tip $2.34 = **$16.51**. Budget $25.00, so $8.49 to spare.

**🪤 Traps**
- Tacos don't include sides: $9.00 is just the two tacos.
- The **Taco Meal Deal** ($17.50) costs $0.50 more than buying its parts.

**🙋 Ask your server**
- "Which do you like better, the Mushroom & Poblano or the Crispy Potato?"

**🔁 Backups**
- Cheaper: **Crispy Potato** tacos, $8.25 ($10.48 all in).
- Splurge: **Comet Combo Plate**, $15.95 ($20.26 all in). Ask if the beans and rice are vegetarian.
"""

GOOD_PEANUT = """**🍽️ Order this**
**Tonkotsu** and **Shoyu Chicken**, plus **Edamame** for the table, *if* the kitchen clears them. Tell your server about the peanut allergy before you order.

**💸 The math**
$36.00 + tax $3.24 + 20% service charge $7.20 = **$46.44** of your $60.00. $13.56 left.

**🪤 Traps**
- Ramen prices are the base: toppings cost extra (Extra chashu is $4.00).
- Edamame with garlic chili is $1.00 more.
- The 20% service charge is the tip. Don't tip on top.

**🙋 Ask your server**
- "I have a peanut allergy. Does the Tonkotsu, Shoyu Chicken or Edamame have any peanuts or peanut oil, or get made near them?"

**🔁 Backups**
- Cheaper: 2x **Build Your Own** ($30.96 all in).
- Also good: 2x **Vegan Miso** ($38.70 all in).
"""


class TestParse(unittest.TestCase):
    def test_demo_menu_structure(self):
        m = menu.parse_menu(TACO)
        self.assertEqual(m["restaurant"], "Taco Comet Diner")
        self.assertEqual([s["name"] for s in m["sections"]], ["Breakfast", "Tacos", "Plates", "Sides", "Drinks"])
        self.assertEqual(len(m["fine_print"]), 1)

    def test_addon_description_is_not_a_dish(self):
        p = demo_plan()
        names = [it["name"] for it in p["items"]]
        self.assertFalse(any("add chicken" in n.lower() for n in names))
        self.assertEqual(item(p, "Veggie Breakfast Burrito")["addons"], [{"label": "bacon", "price": 3.0, "no_for": ["vegetarian"]}])

    def test_price_formats(self):
        cases = {"Taco  $12": 12.0, "Taco  12.50": 12.5, "Taco  12": 12.0, "Taco  12.": 12.0, "Taco ........ 9.75": 9.75,
                 "Pasta  €13,50": 13.5, "Pho Tai - rare steak, basil  14": 14.0}
        for line, want in cases.items():
            c = menu.classify(line)
            self.assertEqual(c["t"], "item", line)
            self.assertEqual(c["price"]["price"], want, line)
        p = menu.plan("Drinks\nCoke 2.50    Sprite 2.75\nBurgers\nClassic Burger  12\nVeggie Burger  11\nCheeseburger  13")
        self.assertEqual(menu.split_multi("Coke 2.50    Sprite 2.75"), ["Coke 2.50", "Sprite 2.75"])
        self.assertEqual(item(p, "Sprite")["price"], 2.75)

    def test_market_unreadable_and_sizes(self):
        self.assertTrue(menu.classify("Lobster Roll  M.P.")["price"]["market"])
        self.assertTrue(menu.classify("Lobster Roll  market price")["price"]["market"])
        self.assertTrue(menu.classify("Ribeye  $[?]")["price"]["unknown"])
        self.assertEqual([(z["label"], z["price"]) for z in menu.classify("Guacamole  S/L 5/9")["price"]["sizes"]], [("S", 5.0), ("L", 9.0)])
        self.assertEqual([z["price"] for z in menu.classify("Soup  Cup 5 / Bowl 8")["price"]["sizes"]], [5.0, 8.0])
        self.assertEqual([z["label"] for z in menu.classify("Wings  6pc 9 / 12pc 16")["price"]["sizes"]], ["6pc", "12pc"])

    def test_numbers_that_are_not_prices(self):
        self.assertNotEqual(menu.classify("serves 4")["t"], "item")
        self.assertNotEqual(menu.classify("Combo #2")["t"], "item")
        self.assertNotEqual(menu.classify("Spice level 1-5")["t"], "item")

    def test_pasted_delivery_app_menu(self):
        p = menu.plan(PHO, budget=20, diets=["vegetarian"])
        self.assertEqual(p["restaurant"], "Pho Lantern Noodle House")
        self.assertEqual(p["format"], "stacked")
        self.assertEqual(item(p, "Pho Tai")["price"], 14.95)
        self.assertEqual(item(p, "Pho Ga")["section"], "Pho")
        self.assertTrue(item(p, "Fresh Coconut")["unreadable"])
        self.assertTrue(item(p, "Pho Dac Biet")["signature"])

    def test_title_case_headers(self):
        p = menu.plan("Trattoria Lumen\nAntipasti\nBruschetta  €6,50\nPrimi\nCacio e pepe  €13,50\nRisotto  €14,00\nDolci\nTiramisu  €7,00")
        self.assertEqual([s["kind"] for s in p["sections"]], ["starter", "main", "dessert"])
        self.assertEqual(p["currency"], "€")

    def test_empty_and_garbage(self):
        with self.assertRaises(menu.MenuError):
            menu.plan("   \n\n")
        with self.assertRaises(menu.MenuError):
            menu.plan("hello there\nthis is not a menu")
        with self.assertRaises(menu.MenuError):
            menu.plan(TACO, budget=0)


class TestDiets(unittest.TestCase):
    def test_vegetarian_statuses(self):
        p = demo_plan()
        self.assertEqual(item(p, "Carnitas")["status"], "NO")
        self.assertEqual(item(p, "Mushroom & Poblano")["status"], "SAFE")
        h = item(p, "Huevos Rancheros")
        self.assertEqual(h["status"], "ASK")
        self.assertIn("lard", " ".join(h["diet"]["vegetarian"]["questions"]))

    def test_negation_and_choice(self):
        p = menu.plan("Mains\nGarden Bowl  11\ngreens, quinoa, no bacon\nEnchiladas  13\ncheese or chicken enchiladas, salsa\nBurger  12")
        self.assertEqual(menu.parse_diets(["veggie"])[0]["key"], "vegetarian")
        q = menu.plan("Mains\nGarden Bowl  11\ngreens, quinoa, no bacon\nEnchiladas  13\ncheese or chicken enchiladas, salsa\nBurger  12",
                      diets=["vegetarian"])
        self.assertEqual(item(q, "Garden Bowl")["status"], "SAFE")
        self.assertEqual(item(q, "Enchiladas")["status"], "SAFE")
        self.assertEqual(item(q, "Enchiladas")["choose"], "cheese")
        self.assertTrue(p["items"])

    def test_allergy_is_never_safe(self):
        p = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"])
        self.assertEqual(p["status_counts"]["SAFE"], 0)
        self.assertEqual(item(p, "Tantanmen")["status"], "NO")
        picked = [l["name"] for l in p["pick"]["lines"]]
        self.assertNotIn("Tantanmen", picked)
        self.assertTrue(p["ask_server"][0]["required"] and "peanut" in p["ask_server"][0]["q"])
        self.assertFalse(any(l["kind"] == "drink" for l in p["pick"]["lines"]))

    def test_halal_and_custom_allergy(self):
        p = menu.plan(TACO, budget=30, diets=["halal"])
        self.assertEqual(item(p, "Carnitas")["status"], "NO")
        self.assertEqual(item(p, "Pollo Asado")["status"], "ASK")
        self.assertIn("halal", " ".join(item(p, "Pollo Asado")["diet"]["halal"]["questions"]))
        self.assertTrue(any("halal" in n for n in p["notes"]))
        m = menu.plan(TACO, budget=30, diets=["allergic to mushrooms"])
        self.assertEqual(item(m, "Mushroom & Poblano")["status"], "NO")
        self.assertIn("mushroom allergy", m["ask_server"][0]["q"])

    def test_meat_words_beyond_the_basics(self):
        p = menu.plan("Primi\nLasagne alla bolognese  15\nRisotto ai funghi  14\nCacio e pepe  13", diets=["vegetarian"])
        self.assertEqual(item(p, "Lasagne alla bolognese")["status"], "NO")
        g = menu.plan("Grill\nRibeye  42\nClassic Burger  14\nVeggie Burger  13\nSides\nCreamed Spinach  9", diets=["vegetarian"])
        self.assertEqual([item(g, n)["status"] for n in ("Ribeye", "Classic Burger", "Veggie Burger")], ["NO", "NO", "SAFE"])
        v = menu.plan("Grill\nRibeye  42\nFilet Mignon  48\nSides\nCreamed Spinach  9\nDrinks\nIced Tea  4", diets=["vegan"])
        self.assertTrue(v["nothing_fits"])
        self.assertEqual(item(v, "Iced Tea")["status"], "SAFE")


class TestMath(unittest.TestCase):
    def test_max_subtotal(self):
        p = demo_plan()
        self.assertEqual(p["max_subtotal"], 19.69)
        P = menu.Planner([], 1, 25.0, 9.0, 18.0, "$")
        self.assertLessEqual(P.math(19.69)["total"], 25.0)
        self.assertGreater(P.math(19.70)["total"], 25.0)

    def test_demo_pick_and_math(self):
        p = demo_plan()
        self.assertEqual([l["name"] for l in p["pick"]["lines"]], ["Mushroom & Poblano", "Chips & Salsa"])
        self.assertEqual(p["pick"]["math"], {"subtotal": 13.0, "tax": 1.17, "tip": 2.34, "total": 16.51, "per_person": 16.51,
                                             "budget": 25.0, "left": 8.49, "over": 0.0})
        self.assertEqual([b["label"] for b in p["backups"]], ["cheaper", "splurge"])

    def test_group_budget(self):
        a = menu.plan(TACO, budget=25, people=2)
        b = menu.plan(TACO, budget=50, people=2, total_budget=True)
        self.assertEqual(a["settings"]["budget_total"], 50.0)
        self.assertEqual(a["max_subtotal"], b["max_subtotal"])
        self.assertLessEqual(a["pick"]["math"]["total"], 50.0)

    def test_service_charge_and_tax_included(self):
        p = menu.plan(RAMEN, budget=30)
        self.assertEqual(p["settings"]["tip_pct"], 20.0)
        q = menu.plan("Mains\nPasta  12\nPizza  14\nSalad  9\nPrices include tax.", budget=20)
        self.assertEqual(q["settings"]["tax_pct"], 0.0)

    def test_over_budget(self):
        p = menu.plan(TACO, budget=8, diets=["vegetarian"])
        self.assertTrue(p["pick"]["over_budget"])
        self.assertEqual(p["pick"]["lines"][0]["name"], "Crispy Potato")
        self.assertGreater(p["pick"]["math"]["over"], 0)

    def test_sharing_size_only_for_groups(self):
        txt = "Mains\nBurger  12\nSalad  10\nFamily Platter (feeds 4)  40\nWings  11"
        one = menu.plan(txt, budget=100)
        self.assertNotIn("Family Platter (feeds 4)", [l["name"] for l in one["pick"]["lines"]] + [b["name"] for b in one["backups"]])
        self.assertTrue(any(t["kind"] == "sharing size" for t in one["traps"]))


class TestTraps(unittest.TestCase):
    def test_demo_traps(self):
        p = demo_plan()
        kinds = [t["kind"] for t in p["traps"]]
        self.assertEqual(p["traps"][0]["kind"], "sides not included")
        combo = next(t for t in p["traps"] if t["kind"] == "combo costs more")
        self.assertEqual((combo["parts_sum"], combo["diff"]), (17.0, 0.5))
        for k in ("market price", "sharing size", "pricey for its section", "service charge"):
            self.assertIn(k, kinds)

    def test_ramen_traps(self):
        p = menu.plan(RAMEN, budget=30)
        sc = next(t for t in p["traps"] if t["kind"] == "service charge")
        self.assertTrue(sc["relevant"])
        combo = next(t for t in p["traps"] if t["kind"] == "combo costs more")
        self.assertEqual(combo["diff"], 1.0)
        self.assertTrue(any(t["kind"] == "toppings extra" and "Extra chashu" in t["detail"] for t in p["traps"]))
        self.assertEqual(item(p, "Extra chashu")["kind"], "addon")


class TestCLI(unittest.TestCase):
    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "menu.py"), *args], cwd=d, capture_output=True, text=True)
            exists = (Path(d) / ".menu" / "plan.json").exists()
        return r, exists

    def test_demo(self):
        r, exists = self.run_cli("--demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PICK: Mushroom & Poblano", r.stdout)
        self.assertTrue(exists)

    def test_empty_file_exit_2(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("")
        try:
            r, _ = self.run_cli(f.name)
            self.assertEqual(r.returncode, 2)
            self.assertIn("empty", r.stderr)
        finally:
            os.unlink(f.name)


class TestChecker(unittest.TestCase):
    def test_good_replies_pass(self):
        self.assertEqual(check_menu.check(GOOD_DEMO, demo_plan()), [])
        peanut = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"])
        self.assertEqual(check_menu.check(GOOD_PEANUT, peanut), [])

    def test_invented_price_fails(self):
        probs = check_menu.check(GOOD_DEMO.replace("$8.25", "$7.95"), demo_plan())
        self.assertTrue(any("$7.95" in p for p in probs))

    def test_missing_and_out_of_order_sections(self):
        no_traps = GOOD_DEMO.split("**🪤 Traps**")[0] + "**🙋" + GOOD_DEMO.split("**🙋")[1]
        self.assertTrue(any("missing section 🪤" in p for p in check_menu.check(no_traps, demo_plan())))
        a, b = GOOD_DEMO.split("**🔁 Backups**")
        swapped = "**🔁 Backups**" + b + "\n" + a
        self.assertTrue(any("out of order" in p for p in check_menu.check(swapped, demo_plan())))

    def test_allergy_guardrails(self):
        peanut = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"])
        claim = GOOD_PEANUT.replace("*if* the kitchen clears them.", "they're peanut-free.")
        self.assertTrue(any("safe for an allergy" in p for p in check_menu.check(claim, peanut)))
        no_q = GOOD_PEANUT.split("**🙋")[0] + "**🙋 Ask your server**\n- Enjoy!\n\n**🔁" + GOOD_PEANUT.split("**🔁")[1]
        self.assertTrue(any("question for the server" in p for p in check_menu.check(no_q, peanut)))
        no_tell = GOOD_PEANUT.replace("Tell your server about the peanut allergy before you order.", "")
        self.assertTrue(any("tell the server" in p for p in check_menu.check(no_tell, peanut)))

    def test_mp_price_fake_dish_and_over_budget(self):
        p = demo_plan()
        mp = GOOD_DEMO.replace("- The **Taco Meal Deal**", "- The Seafood Molcajete runs about $40.00.\n- The **Taco Meal Deal**")
        self.assertTrue(any("Seafood Molcajete" in x for x in check_menu.check(mp, p)))
        fake = GOOD_DEMO.replace("**Crispy Potato** tacos", "**Jackfruit Birria** tacos")
        self.assertTrue(any("isn't on the menu" in x for x in check_menu.check(fake, p)))
        over = menu.plan(TACO, budget=8, diets=["vegetarian"])
        m = over["pick"]["math"]
        txt = (f"**🍽️ Order this**\n**Crispy Potato** ($8.25).\n\n**💸 The math**\n$8.25 + ${m['tax']:.2f} + ${m['tip']:.2f} = ${m['total']:.2f}, "
               f"budget $8.00.\n\n**🪤 Traps**\n- Tacos: sides not included.\n- **Taco Meal Deal** costs more.\n\n**🙋 Ask your server**\n- Which is better?\n\n**🔁 Backups**\n- none\n")
        self.assertTrue(any("over" in x for x in check_menu.check(txt, over)))

    def test_halal_claim_fails(self):
        p = menu.plan(TACO, budget=30, diets=["halal"])
        claim = GOOD_DEMO.replace("Staff pick, marked vegetarian", "It's halal, marked vegetarian")
        self.assertTrue(any("halal" in x for x in check_menu.check(claim, p)))
        self.assertFalse(any("halal" in x for x in check_menu.check(GOOD_DEMO.replace("Staff pick,", "Pork-free, but that isn't the same as halal."), p)))


class TestOrderExport(unittest.TestCase):
    def test_demo_writes_order_script(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "menu.py"), "--demo"], cwd=d, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip().splitlines()[-1], "Export: .menu/order.txt")
            p = json.loads((Path(d) / ".menu" / "plan.json").read_text())
            txt = (Path(d) / ".menu" / "order.txt").read_text(encoding="utf-8")
        m = p["pick"]["math"]
        for l in p["pick"]["lines"]:
            self.assertIn(l["name"], txt)
            self.assertIn(menu.money(l["price"]), txt)
        self.assertIn(f"Subtotal {menu.money(m['subtotal'])} + tax {menu.money(m['tax'])} (9%) + tip {menu.money(m['tip'])}", txt)
        self.assertIn(f"= {menu.money(m['total'])}", txt)
        # a diet was given, so a confirming question comes before the order
        self.assertLess(txt.index("BEFORE YOU ORDER, ASK"), txt.index("THEN ORDER"))
        self.assertIn("Can you confirm there's no meat in the Mushroom & Poblano", txt)

    def test_allergy_script_asks_and_never_claims(self):
        p = menu.plan(RAMEN, budget=60, people=2, total_budget=True, diets=["peanut allergy"])
        txt = menu.order_txt(p)
        allergy_q = next(q["q"] for q in p["ask_server"] if q["allergy"])
        self.assertIn(f'"{allergy_q}"', txt)
        self.assertIn("Tell the server about the allergy first", txt)
        self.assertLess(txt.index(allergy_q), txt.index("THEN ORDER"))
        rx = check_menu.safe_claim_rx(p)
        for line in txt.splitlines():
            if "?" not in line:
                self.assertIsNone(rx.search(line), line)
        self.assertNotRegex(txt.lower(), r"peanut[- ]free|safe for|safe to eat")
        self.assertIn(menu.money(p["pick"]["math"]["total"]), txt)
        self.assertIn("Don't tip on top", txt)  # the menu's service charge is the tip

    def test_no_diet_no_questions_and_nothing_fits(self):
        txt = menu.order_txt(menu.plan(TACO, budget=25))
        self.assertNotIn("BEFORE YOU ORDER", txt)
        self.assertTrue(txt.splitlines()[3].startswith("1. THEN ORDER"))
        p = menu.plan("Grill\nBurger 12.00\nSteak 25.00\nChicken wings 10.00\nPork chop 18.00\n", diets=["vegetarian"])
        self.assertTrue(p["nothing_fits"])
        txt = menu.order_txt(p)
        self.assertIn("Nothing on this menu fits", txt)
        self.assertNotIn("THEN ORDER", txt)

    def test_checker_allows_saved_line(self):
        p = demo_plan()
        line = "\n📎 Saved: .menu/order.txt (what to say to the server: the questions, the order with prices, and the $16.51 total)\n"
        self.assertEqual(check_menu.check(GOOD_DEMO + line, p), [])
        self.assertEqual(check_menu.word_count(GOOD_DEMO + line), check_menu.word_count(GOOD_DEMO))


class TestRecordedRuns(unittest.TestCase):
    def test_every_recorded_run_passes_checker(self):
        runs = sorted((ROOT / "tests" / "runs").glob("*.md"))
        for r in runs:
            plan_path = r.parent / f"{r.stem}.menu" / "plan.json"
            plan = json.loads(plan_path.read_text())
            probs = check_menu.check(r.read_text(), plan)
            self.assertEqual(probs, [], f"{r.name}: {probs}")


class TestFixesFromRecordedRuns(unittest.TestCase):
    """Problems found in tests/runs/: each has its own test."""

    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "menu.py"), *args, "--out", str(Path(d) / "plan.json")],
                               cwd=d, capture_output=True, text=True)
            plan = json.loads((Path(d) / "plan.json").read_text()) if r.returncode == 0 else None
        return r, plan

    # 1. --total-budget: the docs show both forms, and both work the same
    def test_total_budget_takes_amount_or_works_as_switch(self):
        ramen = str(S / "moonbowl-ramen.txt")
        r1, a = self.run_cli(ramen, "--total-budget", "60", "--people", "2")
        r2, b = self.run_cli(ramen, "--budget", "60", "--total-budget", "--people", "2")
        self.assertEqual((r1.returncode, r2.returncode), (0, 0), r1.stderr + r2.stderr)
        for p in (a, b):
            self.assertEqual((p["settings"]["budget_total"], p["settings"]["budget_is"]), (60.0, "total"))
        self.assertEqual(a["pick"]["math"], b["pick"]["math"])
        r3, _ = self.run_cli(ramen, "--total-budget", "--people", "2")
        self.assertEqual(r3.returncode, 2)
        self.assertIn("needs an amount", r3.stderr)
        r4, _ = self.run_cli(ramen, "--budget", "50", "--total-budget", "60")
        self.assertEqual(r4.returncode, 2)
        doc = (ROOT / "SKILL.md").read_text()
        self.assertIn("--total-budget 60", doc)
        self.assertIn("--budget 60 --total-budget", doc)

    # 2. the checker enforces SKILL.md's word limit, not counting a CHECKER: line
    def test_checker_word_limit_matches_skill_md(self):
        doc = (ROOT / "SKILL.md").read_text()
        self.assertIn(f"**{check_menu.MAX_WORDS} words at most**", doc)
        p = demo_plan()
        n = check_menu.MAX_WORDS - check_menu.word_count(GOOD_DEMO) + 1
        filler = "\n" + "\n".join(" ".join(["really"] * 10) for _ in range(n // 10)) + "\n" + " ".join(["really"] * (n % 10)) + "\n"
        long_reply = GOOD_DEMO.replace("so the chips make it a meal.", "so the chips make it a meal." + filler)
        self.assertTrue(any("words" in x for x in check_menu.check(long_reply, p)))
        just_fits = GOOD_DEMO.replace("so the chips make it a meal.", "so the chips make it a meal." + filler.replace("really ", "", 1))
        self.assertEqual(check_menu.word_count(just_fits), check_menu.MAX_WORDS)
        self.assertFalse(any("words" in x for x in check_menu.check(just_fits, p)))
        tagged = "CHECKER: " + " ".join(["ok"] * 60) + "\n" + GOOD_DEMO
        self.assertEqual(check_menu.word_count(tagged), check_menu.word_count(GOOD_DEMO))
        self.assertEqual(check_menu.check(tagged, p), [])

    # 3. someone else's allergy: the server question isn't first person
    def test_allergy_question_for_someone_else(self):
        p = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"], allergy_who="my friend")
        q = p["ask_server"][0]["q"]
        self.assertTrue(q.startswith("My friend has a peanut allergy."), q)
        self.assertNotIn("I have", q)
        self.assertTrue(all(qq.startswith("My friend has") for it in p["items"] for qq in it["diet"]["peanut"]["questions"]))
        r = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"],
                      request="two of us, $60 total, my friend has a peanut allergy")
        self.assertTrue(r["ask_server"][0]["q"].startswith("My friend has a peanut allergy."))
        self.assertEqual(menu.detect_allergy_who("our kids are allergic to sesame"), "our kids")
        self.assertEqual(menu.detect_allergy_who("Sam has a severe shellfish allergy"), "Sam")
        self.assertIsNone(menu.detect_allergy_who("I have a peanut allergy, $25"))
        self.assertTrue(menu.allergy_voice("I have celiac disease. Is it ok?", "my partner").startswith("My partner has celiac"))
        self.assertTrue(menu.allergy_voice("I have a nut allergy. X?", "my kids").startswith("My kids have a nut allergy"))
        mine = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"], request="I have a peanut allergy")
        self.assertTrue(mine["ask_server"][0]["q"].startswith("I have a peanut allergy."))
        c = menu.plan(TACO, budget=30, diets=["allergic to mushrooms"], allergy_who="my date")
        self.assertTrue(c["ask_server"][0]["q"].startswith("My date has a mushroom allergy."))
        self.assertIn("--allergy-who", (ROOT / "SKILL.md").read_text())

    # 4. an allergy warning sign (chili oil for peanuts) keeps a dish out of pick, cheaper and splurge
    def test_allergy_flagged_dish_never_pick_cheaper_or_splurge(self):
        p = menu.plan(RAMEN, budget=60, total_budget=True, people=2, diets=["peanut allergy"])
        flagged = {it["name"] for it in p["items"] if it["diet"]["peanut"]["status"] == "ASK" and it["diet"]["peanut"]["trigger"]}
        self.assertIn("Spicy Miso", flagged)
        used = [l["name"] for o in (p["pick"], p["cheapest"], p["splurge"], *p["backups"]) if o for l in o["lines"]]
        self.assertFalse(flagged & set(used), used)
        # with a big budget the splurge used to be the chili-oil bowl
        big = menu.plan(RAMEN, budget=200, total_budget=True, people=1, diets=["peanut allergy"])
        used = [l["name"] for o in (big["pick"], big["cheapest"], big["splurge"], *big["backups"]) if o for l in o["lines"]]
        self.assertNotIn("Spicy Miso", used)
        # when every dish has a warning sign, it still picks something (and says to ask)
        only = menu.plan("Mains\nSatay Bowl  12\nChili Oil Noodles  11\nThai Curry  13", budget=30, diets=["peanut allergy"])
        self.assertIsNotNone(only["pick"])
        # a non-allergy ASK doesn't trigger this rule
        veg = demo_plan()
        self.assertEqual(veg["splurge"]["name"], "Comet Combo Plate")

    # 5. a legend line is a menu-wide note, not the description of the dish above it
    def test_legend_line_is_not_an_item_description(self):
        txt = ("Noodle Spot\nNOODLES\nGarden Noodles  12\nbok choy, garlic, tofu\nDan Dan Noodles 🌶  14\npork, sesame, chili\n"
               "Plain Udon  11\ndashi broth, scallion\n🌶 = spicy\n(V) = vegetarian, (GF) = gluten-free\n")
        p = menu.plan(txt, diets=["not spicy"])
        udon = item(p, "Plain Udon")
        self.assertNotIn("spicy", udon["desc"].lower())
        self.assertNotIn("vegetarian", udon["desc"].lower())
        self.assertEqual(p["legend"], ["🌶 = spicy", "(V) = vegetarian, (GF) = gluten-free"])
        self.assertTrue(any("Menu key" in n for n in p["notes"]))
        self.assertEqual(udon["diet"]["low-spice"]["why"], [])
        self.assertTrue(item(p, "Dan Dan Noodles")["diet"]["low-spice"]["why"])
        for line in ("🌶 = spicy", "★ = house favorite", "V = vegetarian  GF = gluten free", "Key: 🌱 plant-based", "GF: gluten-free"):
            self.assertEqual(menu.classify(line)["t"], "legend", line)
        for line in ("Carnitas  9.50", "Note: all tacos come on corn tortillas", "Tacos: two per order", "Guacamole  S/L 5/9"):
            self.assertNotEqual(menu.classify(line)["t"], "legend", line)


if __name__ == "__main__":
    unittest.main()

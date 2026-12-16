"""Tests for the newsletter. Nothing here touches the network or the model:
sources._get_json and the model call are swapped for stubs."""

import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import newsletter  # noqa: E402
import notify  # noqa: E402
import sources  # noqa: E402
import veggie_menu  # noqa: E402
from newsletter import EMOJI, PLACEHOLDER, Words  # noqa: E402


class Stubbed(unittest.TestCase):
    def stub(self, fn, image=b"PNG"):
        for name, value in (("_get_json", fn), ("_get_bytes", lambda url: image)):
            self.addCleanup(setattr, sources, name, getattr(sources, name))
            setattr(sources, name, value)


def write_list(text):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
        handle.write(text)
    return handle.name


class TestContacts(unittest.TestCase):
    def test_repo_list_is_readable_and_named(self):
        people = notify.contacts()
        self.assertTrue(people, "recipients.txt has no addresses")
        for name, address in people:
            self.assertIn("@", address)
            self.assertNotIn("@", name)

    def test_all_three_line_forms(self):
        path = write_list(
            "# c\n"
            "Dr. Bott <bott@x.dk>\n"
            "Miss Leschly  lesch@x.dk   # trailing comment\n"
            "bare@y.dk\n"
            "Dr. Bott bott@x.dk\n"  # repeated address: ignored
        )
        self.assertEqual(
            notify.contacts(path),
            [("Dr. Bott", "bott@x.dk"), ("Miss Leschly", "lesch@x.dk"), ("", "bare@y.dk")],
        )
        self.assertEqual(notify.recipients(path), ["bott@x.dk", "lesch@x.dk", "bare@y.dk"])

    def test_non_ascii_names(self):
        self.assertEqual(notify.contacts(write_list("Kris Sørensen k@x.dk\n")),
                         [("Kris Sørensen", "k@x.dk")])


class TestNoRepeats(Stubbed):
    def test_joke_skips_seen_ids(self):
        jokes = [{"id": i, "safe": True, "type": "single", "joke": f"j{i}"} for i in (1, 2, 3)]
        self.stub(lambda url: {"jokes": jokes})
        self.assertEqual(sources.joke({1, 2}).id, 3)

    def test_joke_gives_up_quietly(self):
        self.stub(lambda url: {"jokes": [{"id": 1, "safe": True, "type": "single", "joke": "x"}]})
        self.assertIsNone(sources.joke({1}))

    def test_papers_skip_seen_and_sort_by_upvotes(self):
        items = [{"paper": {"id": pid, "title": pid, "summary": "S. T.", "upvotes": up}}
                 for pid, up in (("a", 5), ("b", 50), ("c", 20), ("d", 10))]
        self.stub(lambda url: items)
        found = sources.papers({"b"}, today=date(2026, 11, 22), count=2)
        self.assertEqual([p.id for p in found], ["c", "d"])
        self.assertEqual(found[0].summary, "S.")
        self.assertEqual(found[0].url, "https://arxiv.org/abs/c")
        self.assertEqual(found[0].list_url, "https://huggingface.co/papers/week/2026-W47")

    def test_papers_use_the_week_of_the_latest_sunday(self):
        urls = []
        self.stub(lambda url: urls.append(url) or [])
        for day, week in ((22, "W47"), (23, "W47"), (24, "W47"), (29, "W48")):
            sources.papers(set(), today=date(2026, 11, day))  # Sun, Mon, Tue, Sun
            hf = [u for u in urls if "huggingface" in u][-1]
            self.assertIn(f"week=2026-{week}", hf, f"2026-11-{day}")

    def test_papers_late_monday_run_uses_sundays_week(self):
        # GitHub's cron can start Sunday's 22:05 UTC send hours late, on Monday.
        # The new ISO week has no papers yet, so Sunday's week is the right one.
        urls = []
        self.stub(lambda url: urls.append(url) or
                  [{"paper": {"id": "a", "title": "A", "summary": "S.", "upvotes": 1}}])
        [paper] = sources.papers(set(), today=date(2026, 11, 23))  # a Monday
        self.assertIn("week=2026-W47", urls[0])
        self.assertEqual(paper.list_url, "https://huggingface.co/papers/week/2026-W47")

    def test_comic_skips_seen_numbers(self):
        def fake(url):
            if "explainxkcd" in url:
                return {"query": {"categorymembers": [
                    {"title": "329: Turing Test"}, {"title": "1263: Reassuring"}, {"title": "unixkcd"}]}}
            return {"safe_title": "Reassuring", "img": "i.png", "alt": "a"}
        self.stub(fake)
        found = sources.comic({329})
        self.assertEqual((found.num, found.image), (1263, b"PNG"))
        self.assertIsNone(sources.comic({329, 1263}))


class TestSafety(unittest.TestCase):
    def test_only_the_mailing_list_is_mailed(self):
        listed = ["marcus.presutti.eu@gmail.com", "abott@gnhearing.com"]
        notify.check_allowed(["Marcus.Presutti.EU@gmail.com", "abott@gnhearing.com"], listed)
        with self.assertRaises(SystemExit):
            notify.check_allowed(["marcus.presutti.eu@gmail.com", "stranger@x.dk"], listed)

    def test_the_whole_list_is_on(self):
        self.assertEqual(len(notify.recipients()), 8)
        notify.check_allowed(notify.recipients())
        notify.check_allowed(["marcus.presutti.eu@gmail.com"])  # what test-send.yml uses

    def test_mail_carries_the_comic_as_an_inline_image(self):
        sent = []

        class FakeSMTP:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def starttls(self): pass
            def login(self, *a): pass
            def send_message(self, mail): sent.append(mail)
        original = notify.smtplib.SMTP
        notify.smtplib.SMTP = FakeSMTP
        self.addCleanup(setattr, notify.smtplib, "SMTP", original)
        os.environ["SMTP_PASSWORD"] = "x"
        self.addCleanup(os.environ.pop, "SMTP_PASSWORD")
        html = newsletter.html(issue(), "x")
        notify.send_each([("x", "marcus.presutti.eu@gmail.com", "s", "t", html)],
                         images=newsletter.images(issue()))
        [mail] = sent
        [image] = [part for part in mail.walk() if part.get_content_maintype() == "image"]
        self.assertEqual(image["Content-ID"], "<xkcd-comic>")
        self.assertEqual(image.get_content(), b"PNGDATA")
        self.assertIn('src="cid:xkcd-comic"', mail.get_body(("html",)).get_content())

    def test_send_refuses_before_connecting(self):
        connected = []
        original = notify.smtplib.SMTP
        notify.smtplib.SMTP = lambda *a, **k: connected.append(a)
        self.addCleanup(setattr, notify.smtplib, "SMTP", original)
        with self.assertRaises(SystemExit):
            notify.send_each([("", "someone@else.dk", "s", "t", "h")])
        self.assertEqual(connected, [])


def yahoo(points):
    from datetime import datetime, timezone
    stamps = [int(datetime(d.year, d.month, d.day, 8, tzinfo=timezone.utc).timestamp()) for d, _ in points]
    return {"chart": {"result": [{"meta": {"shortName": "GN Store Nord", "currency": "DKK"},
                                  "timestamp": stamps,
                                  "indicators": {"quote": [{"close": [c for _, c in points]}]}}]}}


class TestStock(Stubbed):
    def test_month_with_the_latest_week_marked(self):
        # Thu 12/11, Fri 13/11, then Mon 16 .. Wed 18/11 (a short week), one null.
        points = [(date(2026, 11, 12), 90.0), (date(2026, 11, 13), 100.0),
                  (date(2026, 11, 16), 104.0), (date(2026, 11, 17), None), (date(2026, 11, 18), 95.0)]
        self.stub(lambda url: yahoo(points))
        s = sources.stock()
        self.assertEqual((s.name, s.exchange), ("GN Store Nord", "Nasdaq Copenhagen: GN"))
        self.assertEqual(len(s.month), 4)
        self.assertEqual([d.day for d, _ in s.week], [16, 18])
        self.assertEqual(s.previous_close, 100.0)
        self.assertAlmostEqual(s.change_pct, -5.0)

    def test_every_listed_stock_in_order_and_a_failing_one_is_skipped(self):
        points = [(date(2026, 11, 20), 100.0), (date(2026, 11, 27), 90.0)]

        def fake(url):
            if "AMP.MI" in url:
                return yahoo(points)
            if "BAD" in url:
                raise OSError("down")
            return yahoo([(date(2026, 11, 20), 100.0), (date(2026, 11, 27), 110.0)])
        self.stub(fake)
        listings = (*sources.STOCKS, sources.Listing("Broken", "BAD.X", "Nowhere"))
        found = sources.stocks(listings)
        self.assertEqual([s.name for s in found], ["GN Store Nord", "Amplifon"])
        self.assertAlmostEqual(found[1].change_pct, -10.0)

    def test_no_stocks_at_all_leaves_the_section_out(self):
        self.stub(lambda url: (_ for _ in ()).throw(OSError("down")))
        self.assertIsNone(sources.stocks())

    def test_rows_are_green_up_and_red_down(self):
        html = newsletter._stocks_html(issue().stocks)
        self.assertRegex(html, rf'color:{newsletter.UP};[^>]*>▲ \+10\.00 \(\+10\.0%\)</td>')
        self.assertRegex(html, rf'color:{newsletter.DOWN};[^>]*>▼ -1\.00 \(-10\.0%\)</td>')
        self.assertIn("Amplifon", html)
        self.assertIn("week to Fri 20 Nov", html)

    def test_text_lists_each_stock_on_a_line(self):
        text = newsletter.text(issue(), "x")
        self.assertIn("== STOCKS, WEEK TO FRI 20 NOV ==", text)
        self.assertRegex(text, r"GN Store Nord +110\.00 DKK  ▲ \+10\.00 \(\+10\.0%\)  Nasdaq Copenhagen: GN")
        self.assertRegex(text, r"Amplifon +9\.00 EUR  ▼ -1\.00 \(-10\.0%\)  Borsa Italiana: AMP")


def hn_hit(oid, title, points, url="https://x.dev/", comments=5):
    return {"objectID": oid, "title": title, "points": points, "url": url, "num_comments": comments}


class TestNewsAndTools(Stubbed):
    def test_news_is_ai_only_clean_unseen_and_by_points(self):
        hits = [hn_hit("1", "Nvidia reinstates its CEO", 2800), hn_hit("2", "Ladybird is in alpha", 2400),
                hn_hit("3", "Holy shit: what the new LLMs can do", 2000), hn_hit("4", "GLM-5.4 released", 1100),
                hn_hit("5", "Claude Code study", 900), hn_hit("6", "Ask HN: AI at work?", 500, url=None)]
        urls = []
        self.stub(lambda url, **k: urls.append(url) or {"hits": hits})
        found = sources.news({"5"}, count=5)
        self.assertEqual([n.id for n in found], ["1", "4", "6"])
        self.assertEqual(found[2].url, "https://news.ycombinator.com/item?id=6")
        self.assertIn("tags=story", urls[0])

    def test_a_second_post_of_the_same_story_is_skipped(self):
        hits = [hn_hit("1", "Nvidia Reinstates Jensen Huang as CEO", 2864),
                hn_hit("2", "Jensen Huang Reinstated as Nvidia CEO", 1714),
                hn_hit("3", "Nvidia earnings beat estimates", 900)]
        self.stub(lambda url, **k: {"hits": hits})
        self.assertEqual([n.id for n in sources.news(set())], ["1", "3"])

    def test_nvidia_is_news_but_not_a_tool(self):
        self.assertTrue(sources.is_ai("Old Nvidia tech demos", news=True))
        self.assertFalse(sources.is_ai("Old Nvidia tech demos"))

    def test_more_ai_terms(self):
        for title in ("Fine-tuning Qwen3 on a laptop", "Why RAG fails", "A new MoE model",
                      "Running llama.cpp on a Pi", "Vibe coding considered harmful", "Claude Code study",
                      "Prompt injection in the wild", "Small language models win", "Ternary Bonsai 2.5 27B",
                      "Jev is probably Qwen3.5-35B-A3B", "Dario is hyping the dangers of OSS models",
                      "Moat: OpenRouter replacement", "Google's new attention achieves comparable model quality"):
            self.assertTrue(sources.is_ai(title), title)
        self.assertTrue(sources.is_ai("Waymo expands to Denmark", news=True))
        self.assertFalse(sources.is_ai("Waymo expands to Denmark"))

    def test_machine_learning_in_general_counts(self):
        for title in ("Speech enhancement for hearing aids with deep learning", "A gentle intro to XGBoost",
                      "PyTorch 3.0", "YOLOv12 object detection", "Mamba-3 beats transformers",
                      "Sparse autoencoders find features", "NeurIPS 2026 best papers",
                      "Time series forecasting models compared", "Recommendation systems at Spotify",
                      "Voice cloning scams", "Kaggle grandmaster interview", "Computer use agents"):
            self.assertTrue(sources.is_ai(title), title)

    def test_future_versions_match(self):
        for title in ("GPT-7 rumours", "Claude Opus 6", "Gemini 3.5 Pro", "Qwen4-72B", "Llama-5 Scout",
                      "o3 pro pricing", "AlphaFold 4"):
            self.assertTrue(sources.is_ai(title), title)

    def test_no_ai_in_everyday_words(self):
        for title in ("Rag doll physics in Godot", "The attention economy", "Prompt delivery",
                      "A sonnet a day", "Moe Szyslak tribute", "Startup raises $27B", "1Password incident",
                      "Use su without a password", "Granite countertops", "SpaceX Falcon 9 launch",
                      "O2 network outage", "He was adept at chess", "Jules Verne", "My windsurf trip"):
            self.assertFalse(sources.is_ai(title, news=True), title)

    def test_show_hn_and_sensitive_titles_are_not_news(self):
        hits = [hn_hit("1", "Show HN: An AI agent for diffs", 900),
                hn_hit("2", "States sue to stop Grok generating revenge porn", 800),
                hn_hit("3", "OpenAI ships a device", 700)]
        self.stub(lambda url, **k: {"hits": hits})
        self.assertEqual([n.id for n in sources.news(set())], ["3"])

    def test_ai_words_are_whole_words(self):
        self.assertTrue(sources.is_ai("New AI model"))
        self.assertTrue(sources.is_ai("OpenAI's GPT-6"))
        self.assertFalse(sources.is_ai("Maintaining Debian"))
        self.assertFalse(sources.is_ai("Rails 9 is out"))

    def test_tools_merge_github_topics_then_show_hn(self):
        def fake(url, headers=None):
            if "github" in url:
                topic = re.search(r"topic%3A([\w-]+)", url).group(1)
                repos = {"llm": [("a/one", 50), ("a/two", 400)], "mcp": [("a/two", 400), ("a/three", 90)]}
                return {"items": [{"full_name": n, "stargazers_count": st, "html_url": f"https://github.com/{n}",
                                   "description": "d"} for n, st in repos.get(topic, [])]}
            return {"hits": [hn_hit("9", "Show HN: Patchy – an AI agent for diffs", 136),
                             hn_hit("8", "Show HN: A synth patch game", 150),
                             hn_hit("7", "Show HN: Quill - LLM notes", 90)]}
        self.stub(fake)
        found = sources.tools({"github:a/three"})
        self.assertEqual([t.id for t in found], ["github:a/two", "github:a/one", "hn:9", "hn:7"])
        self.assertEqual((found[2].name, found[2].description), ("Patchy", "an AI agent for diffs"))
        self.assertEqual(found[3].name, "Quill")

    def test_one_failing_topic_skips_only_that_topic(self):
        def fake(url, headers=None):
            if "github" in url:
                if "topic%3Allm+" in url:
                    raise OSError("rate limited")
                if "topic%3Aai+" in url:
                    return {"items": [{"full_name": "a/one", "stargazers_count": 5,
                                       "html_url": "https://github.com/a/one", "description": "d"}]}
                return {"items": []}
            return {"hits": []}
        self.stub(fake)
        self.assertEqual([t.id for t in sources.tools(set())], ["github:a/one"])

    def test_tools_survive_one_source_failing(self):
        def fake(url, headers=None):
            if "github" in url:
                raise OSError("rate limited")
            return {"hits": [hn_hit("9", "Show HN: Patchy, an AI agent", 136)]}
        self.stub(fake)
        self.assertEqual([t.source for t in sources.tools(set())], ["Show HN"])


class TestMenu(unittest.TestCase):
    FIXTURES = ROOT / "tests" / "fixtures"

    def test_parses_a_saved_week(self):
        week = veggie_menu.parse((self.FIXTURES / "week36.html").read_text(encoding="utf-8"))
        self.assertEqual((week.number, week.monday), ("36", date(2026, 8, 31)))
        self.assertEqual([d.name for d in week.days_with("FISH DAY")], ["Friday"])
        self.assertTrue(week.days[0].dishes[0].title.startswith("Risotto with mushrooms"))

    def test_one_fish_day_and_one_veggie_day(self):
        for name, fish, veggie in (("week35", "Thursday", "Wednesday"),
                                   ("week36", "Friday", "Monday")):
            week = veggie_menu.parse((self.FIXTURES / f"{name}.html").read_text(encoding="utf-8"))
            self.assertEqual(week.highlights(), {fish: "FISH", veggie: "VEGGIE"}, name)

    def test_highlights_are_judged_by_the_main_dish(self):
        D, Day = veggie_menu.Dish, veggie_menu.Day
        week = veggie_menu.Week("", "", None, [
            Day("Monday", None, [D("Chicken curry"), D("Vegan chili", ["VEGAN"])]),
            Day("Tuesday", None, [D("Baked salmon with rice"), D("Pasta")]),
            Day("Wednesday", None, [D("Lentil stew", ["VEGAN"]), D("Pork")]),
            Day("Thursday", None, [D("Mushroom risotto", ["VEGETARIAN"])]),
            Day("Friday", None, [D("Pork roast"), D("Fish cakes")]),
        ])
        # Salmon as the main dish beats fish as a side; the first tagged
        # veggie main wins over a later one; a vegan side does not count.
        self.assertEqual(week.highlights(), {"Tuesday": "FISH", "Wednesday": "VEGGIE"})

    def test_catch_of_the_day_is_fish(self):
        # Week 51 2026: nothing tagged by the canteen; Tuesday's fish is "catch of the day".
        D, Day = veggie_menu.Dish, veggie_menu.Day
        week = veggie_menu.Week("", "", None, [
            Day("Monday", None, [D("Creamy pasta with chicken strips.")]),
            Day("Tuesday", None, [D("Oven-baked cabbage, potatoes, and mustard sauce. "
                                    "Catch of the day and beetroots."), D("Falafel")]),
            Day("Wednesday", None, [D("Braised red cabbage. Sauteed potatoes and pork neck fillet.")]),
            Day("Thursday", None, [D("Cauliflower curry and roasted sweet potatoes")]),
            Day("Friday", None, [D("Swedish sausage dish")]),
        ])
        self.assertEqual(week.highlights(), {"Tuesday": "FISH", "Thursday": "VEGGIE"})

    def test_no_fish_no_fish_tag(self):
        D, Day = veggie_menu.Dish, veggie_menu.Day
        week = veggie_menu.Week("", "", None, [Day("Monday", None, [D("Beef stew")]),
                                               Day("Tuesday", None, [D("Pork chops")])])
        self.assertEqual(week.highlights(), {})

    def test_a_week_ends_on_saturday_morning(self):
        # Week 51 of 2026 is Mon 14 - Sun 20 December.
        for day in range(14, 19):  # Monday to Friday: this week
            self.assertEqual(veggie_menu.target_monday(date(2026, 12, day)), date(2026, 12, 14))
        for day in (19, 20, 21):  # Saturday, Sunday and Monday: week 52
            self.assertEqual(veggie_menu.target_monday(date(2026, 12, day)), date(2026, 12, 21))

    def test_mixed_case_mentions_are_not_tags(self):
        week = veggie_menu.parse((self.FIXTURES / "week35.html").read_text(encoding="utf-8"))
        self.assertEqual(week.days[2].dishes[1].tags, [])

    def test_an_unpublished_week_is_left_out(self):
        original = veggie_menu.get_upcoming_week
        veggie_menu.get_upcoming_week = lambda today=None: veggie_menu.Week("", "", None, [])
        self.addCleanup(setattr, veggie_menu, "get_upcoming_week", original)
        self.assertIsNone(sources.menu(date(2026, 11, 29)))


class TestPaperSources(Stubbed):
    def test_falls_back_to_alphaxiv(self):
        def fake(url):
            if "huggingface" in url:
                raise ConnectionError("down")
            return {"papers": [{"id": "u1", "universal_paper_id": "2611.1", "title": "Seen"},
                               {"id": "u2", "universal_paper_id": "2611.22222", "title": "New  one",
                                "feed_description": "Does X.", "metrics": {"public_total_votes": 4}}]}
        self.stub(fake)
        [paper] = sources.papers({"2611.1"}, today=date(2026, 11, 22))
        self.assertEqual((paper.title, paper.source, paper.upvotes), ("New one", "alphaXiv", 4))
        self.assertEqual(paper.url, "https://arxiv.org/abs/2611.22222")
        self.assertEqual(paper.list_url, sources.ALPHAXIV_WEEK_PAGE)

    def test_alphaxiv_only_papers_link_to_alphaxiv(self):
        def fake(url):
            if "huggingface" in url:
                raise ConnectionError("down")
            return {"papers": [{"id": "u", "universal_paper_id": "2611.harness-cg", "title": "T"}]}
        self.stub(fake)
        [paper] = sources.papers(set(), today=date(2026, 11, 22))
        self.assertEqual(paper.url, "https://www.alphaxiv.org/abs/2611.harness-cg")

    def test_both_down_leaves_the_section_out(self):
        def fake(url):
            raise ConnectionError("down")
        self.stub(fake)
        self.assertIsNone(sources.papers(set(), today=date(2026, 11, 22)))


def issue(words=None):
    return newsletter.Issue(
        date(2026, 11, 22),
        [sources.Stock("GN Store Nord", "DKK", [(date(2026, 11, 13), 100.0), (date(2026, 11, 20), 110.0)], 1,
                       "Nasdaq Copenhagen: GN"),
         sources.Stock("Amplifon", "EUR", [(date(2026, 11, 13), 10.0), (date(2026, 11, 20), 9.0)], 1,
                       "Borsa Italiana: AMP")],
        [sources.Paper("2611.12345", "Paper <one>", "Sum.", 9,
                       list_url="https://huggingface.co/papers/week/2026-W47")],
        sources.Comic(329, "Turing Test", "https://imgs.xkcd.com/comics/turing_test.png", "alt",
                      image=b"PNGDATA"),
        sources.Joke(7, "Why?", "Because."),
        words=words or Words(f"Good evening, {PLACEHOLDER}.", "Hello & welcome.", "Farewell, kind soul."),
        menu=veggie_menu.Week("30. November - 4. December 2026", "Week 49", date(2026, 11, 30), [
            veggie_menu.Day("Monday", date(2026, 11, 30), [
                veggie_menu.Dish("Lentil dal", ["VEGAN"]), veggie_menu.Dish("Roast pork")]),
            veggie_menu.Day("Friday", date(2026, 12, 4), [veggie_menu.Dish("Cod", ["FISH DAY"])]),
        ]),
        news=[sources.News("41", "Claude <5> ships", "https://www.example.com/a", 900, 300)],
        tools=[sources.Tool("github:o/llm.asm", "o/llm.asm", "https://github.com/o/llm.asm",
                            "Tiny inference", 3424, "GitHub"),
               sources.Tool("hn:42", "Patchy", "https://patchy.dev", "", 136, "Show HN")],
    )


def reply(**pieces):
    return lambda request: json.dumps(pieces)


class TestAIfred(unittest.TestCase):
    def test_the_model_is_asked_once_and_told_nothing_specific(self):
        seen = []

        def call(request):
            seen.append(request)
            return json.dumps({"greeting": f"Hello {PLACEHOLDER}", "letter": f"Up 10% {EMOJI}",
                               "farewell": "Bye"})
        words = newsletter.write(issue(), call=call)
        self.assertEqual(len(seen), 1)
        prompt = seen[0]["messages"][1]["content"]
        # The intro is generic: no numbers, titles or punchlines reach the model.
        for detail in ("10.0", "110", "Turing Test", "Paper <one>", "Why?", "Because."):
            self.assertNotIn(detail, prompt)
        self.assertEqual(words.greet("Dr. Bott"), "Hello Dr. Bott")

    def test_model_failure_falls_back_to_the_template(self):
        def broken(request):
            raise ConnectionError("no ollama")
        words = newsletter.write(issue(), call=broken)
        self.assertIn(PLACEHOLDER, words.greeting)
        self.assertNotIn("10.0", words.letter)
        self.assertIn(EMOJI, words.letter)

    def test_garbage_reply_falls_back(self):
        words = newsletter.write(issue(), call=lambda r: "not json")
        self.assertIn(PLACEHOLDER, words.greeting)

    def test_missing_placeholder_is_added(self):
        words = newsletter.write(issue(), call=reply(greeting="Good evening, sir.", letter="L",
                                                     farewell="F"))
        self.assertEqual(words.greet("Miss Leschly"), "Dear Miss Leschly, good evening, sir.")

    def test_placeholder_variants_and_duplicates(self):
        words = newsletter.write(issue(), call=reply(greeting="Ah, { NAME } and {name}.",
                                                     letter=f"Hi {PLACEHOLDER}", farewell="F"))
        self.assertEqual(words.greet("Dr. Bott"), "Ah, Dr. Bott and .")
        self.assertNotIn(PLACEHOLDER, words.letter)

    def test_long_intro_is_cut_to_one_sentence(self):
        words = newsletter.write(issue(), call=reply(
            greeting=f"Hi {PLACEHOLDER}", letter="One. Two! Three? Four.", farewell="A. B. C. D."))
        self.assertEqual(words.letter, f"One. {EMOJI}")  # the emoji is added when missing
        self.assertEqual(words.farewell, "A. B. C.")

    def test_intro_is_one_paragraph_at_body_size(self):
        html = newsletter.html(issue(), "Dr. Bott")
        self.assertRegex(html, r'<div style="font-size:15px;[^"]*">\s*Good evening, Dr. Bott\. '
                               r'Hello &amp; welcome\.</div>')
        self.assertTrue(newsletter.text(issue(), "Dr. Bott").startswith(
            "Good evening, Dr. Bott. Hello & welcome.\n"))

    def test_greeting_is_cut_to_one_sentence(self):
        words = newsletter.write(issue(), call=reply(
            greeting=f"Dear {PLACEHOLDER}, welcome. Please accept my bow.", letter="L", farewell="F"))
        self.assertEqual(words.greet("Dr. Bott"), "Dear Dr. Bott, welcome.")

    def test_emoji_is_guaranteed(self):
        words = newsletter.write(issue(), call=reply(greeting=f"Hi {PLACEHOLDER}", letter="L",
                                                     farewell="F"))
        self.assertIn(EMOJI, words.greeting + words.letter + words.farewell)

    def test_no_name_gets_a_polite_default(self):
        self.assertEqual(issue().words.greet(""), f"Good evening, {newsletter.DEFAULT_NAME}.")


class TestRender(unittest.TestCase):
    def test_html_is_personal_escaped_and_signed(self):
        html = newsletter.html(issue(), "Dr. Bott")
        self.assertIn("Good evening, Dr. Bott.", html)
        self.assertIn("Paper &lt;one&gt;", html)
        self.assertIn("Hello &amp; welcome.", html)
        self.assertIn("Farewell, kind soul.", html)
        self.assertIn(newsletter.SIGNATURE, html)
        # The farewell closes the mail: it comes after every section.
        self.assertGreater(html.index("Farewell"), html.index("Joke of the week"))

    def test_text_ends_with_the_signed_farewell(self):
        text = newsletter.text(issue(), "Dr. Bott").rstrip()
        self.assertTrue(text.startswith("Good evening, Dr. Bott."))
        self.assertTrue(text.endswith(f"— {newsletter.SIGNATURE}"))

    def test_missing_sections_are_left_out(self):
        bare = issue()
        bare.stocks = bare.papers = bare.comic = bare.joke = None
        html = newsletter.html(bare, "x")
        self.assertNotIn("xkcd", html)
        self.assertIn("Farewell", html)

    def test_subject_names_the_week_that_starts_tomorrow(self):
        # Sunday 22/11/2026 closes ISO week 47; the issue opens week 48.
        self.assertEqual(newsletter.subject(issue()), f"{EMOJI} AI-fred's weekly · Week 48")

    SECTIONS = ("Canteen menu · week 49", "Stocks this week", "AI &amp; tech news",
                "New AI tools", "ML papers of the week", ">xkcd<", "Joke of the week")

    def test_sections_come_in_order_and_alternate(self):
        html = newsletter.html(issue(), "x")
        order = [html.index(h) for h in self.SECTIONS]
        self.assertEqual(order, sorted(order))
        cells = re.findall(r'<td style="padding:[^"]*background:(#[0-9a-f]{6});', html)
        W, S = newsletter.WHITE, newsletter.SHADE
        # intro, menu, stocks, news, tools, papers, xkcd (swapped up onto white), joke, farewell
        self.assertEqual(cells, [W, S, W, S, W, S, W, S, W])
        self.assertNotIn(f"border-top:1px solid {newsletter.RULE};\">", html)

    def test_xkcd_lands_on_white_without_a_hairline_when_a_section_is_missing(self):
        bare = issue()
        bare.stocks = None
        html = newsletter.html(bare, "x")
        cells = re.findall(r'<td style="padding:[^"]*background:(#[0-9a-f]{6});', html)
        W, S = newsletter.WHITE, newsletter.SHADE
        self.assertEqual(cells, [W, S, W, S, W, S, W, S])
        self.assertNotIn(f"border-top:1px solid {newsletter.RULE};\">", html)

    def test_comic_stays_after_the_joke_when_that_is_already_white(self):
        bare = issue()
        bare.stocks = None  # one section fewer: the comic lands on white as it is
        self.assertEqual(newsletter.section_order(bare)[-2:], ["joke", "comic"])

    def test_without_a_joke_to_swap_with_the_comic_is_forced_white(self):
        bare = issue()
        bare.joke = bare.stocks = None  # the comic would land on a shaded row
        html = newsletter.html(bare, "x")
        cells = re.findall(r'<td style="padding:[^"]*background:(#[0-9a-f]{6});', html)
        W, S = newsletter.WHITE, newsletter.SHADE
        # intro, menu, news, tools, papers, xkcd (forced white, hairline), farewell
        self.assertEqual(cells, [W, S, W, S, W, W, S])
        self.assertIn(f"border-top:1px solid {newsletter.RULE};\">", html)

    def test_unpublished_menu_gets_a_placeholder_section(self):
        bare = issue()
        bare.menu = None
        link = "https://gn.foodbycoor.dk/lautrupbjerg-6/da/ugemenu"
        html, text = newsletter.html(bare, "x"), newsletter.text(bare, "x")
        self.assertIn(f"Canteen menu · week {bare.week}", html)
        self.assertIn(f'Next week\'s menu isn\'t published yet: see <a href="{link}"', html)
        self.assertIn(f"  Next week's menu isn't published yet: see {link}", text)
        self.assertEqual(newsletter.section_order(bare)[0], "menu")

    def test_text_has_the_same_order(self):
        text = newsletter.text(issue(), "x")
        heads = ("== CANTEEN MENU, WEEK 49", "== STOCKS", "== AI & TECH NEWS", "== AI TOOLS",
                 "== ML PAPERS", "== XKCD", "== JOKE")
        order = [text.index(h) for h in heads]
        self.assertEqual(order, sorted(order))
        self.assertIn("  Monday 30/11 [VEGGIE]\n    - Lentil dal", text)
        self.assertIn("  Friday 04/12 [FISH]\n    - Cod", text)
        self.assertIn("3,424 stars on GitHub", text)

    def test_menu_news_and_tools_render(self):
        html = newsletter.html(issue(), "x")
        self.assertRegex(html, r">Mon<span[^>]*> 30/11</span><div[^>]*><span[^>]*>VEGGIE</span>")
        self.assertRegex(html, r">Fri<span[^>]*> 04/12</span><div[^>]*><span[^>]*>FISH</span>")
        self.assertEqual((html.count(">VEGGIE</span>"), html.count(">FISH</span>")), (1, 1))
        self.assertNotIn(">VEGAN</span>", html)
        self.assertIn("Claude &lt;5&gt; ships", html)
        self.assertIn("example.com &middot;", html)
        self.assertIn('href="https://news.ycombinator.com/item?id=41"', html)
        self.assertIn("&#9733; 3,424 stars on GitHub", html)
        self.assertIn("&#9650; 136 points on Show HN", html)

    def test_paper_title_links_the_article_and_upvotes_the_week(self):
        html = newsletter.html(issue(), "x")
        self.assertIn('<a href="https://arxiv.org/abs/2611.12345" ', html)
        self.assertRegex(html, r'<a href="https://huggingface.co/papers/week/2026-W47" '
                               r'[^>]*>&#9650; 9 upvotes on Hugging Face')
        self.assertIn("https://huggingface.co/papers/week/2026-W47", newsletter.text(issue(), "x"))

    def test_comic_is_embedded_not_linked(self):
        html = newsletter.html(issue(), "x")
        self.assertIn('src="cid:xkcd-comic"', html)
        self.assertNotIn('src="https://imgs.xkcd.com', html)
        self.assertEqual(newsletter.images(issue()), [("xkcd-comic", b"PNGDATA", "png")])
        # A browser preview cannot resolve cid:, so it links the image instead.
        self.assertIn('src="https://imgs.xkcd.com/comics/turing_test.png"',
                      newsletter.html(issue(), "x", embedded=False))

    def test_failed_download_falls_back_to_the_link(self):
        bare = issue()
        bare.comic.image = b""
        self.assertIn('src="https://imgs.xkcd.com/comics/turing_test.png"', newsletter.html(bare, "x"))
        self.assertEqual(newsletter.images(bare), [])

    def test_stock_is_never_written_as_a_domain(self):
        for out in (newsletter.html(issue(), "x"), newsletter.text(issue(), "x")):
            self.assertNotIn("GN.CO", out)
            self.assertIn("Nasdaq Copenhagen: GN", out)

    def test_no_explain_xkcd_link(self):
        self.assertNotIn("explainxkcd", newsletter.html(issue(), "x"))

    def test_ai_fred_knows_the_week_starts_tomorrow(self):
        text = newsletter.facts(issue(), mood="calm")
        self.assertIn("Sunday 22 November 2026, in the evening", text)
        self.assertIn("On Monday 23 November, week 48 begins", text)

    def test_a_late_monday_run_is_still_for_that_week(self):
        late = issue()
        late.when = date(2026, 11, 23)  # the Sunday run, started by GitHub on Monday
        self.assertEqual(late.week, 48)
        self.assertIn("It is week 48, which began on Monday 23 November",
                      newsletter.facts(late, mood="calm"))

    def test_record_appends_what_was_sent(self):
        history = newsletter.record(issue(), {"jokes": [1], "papers": [], "xkcd": []})
        self.assertEqual(history, {"jokes": [1, 7], "papers": ["2611.12345"], "xkcd": [329],
                                   "news": ["41"], "tools": ["github:o/llm.asm", "hn:42"]})


def at(*parts):
    return datetime(*parts, tzinfo=notify.COPENHAGEN)


class TestDrafts(unittest.TestCase):
    def path(self):
        handle = tempfile.NamedTemporaryFile(suffix=".pickle", delete=False)
        handle.close()
        self.addCleanup(os.remove, handle.name)
        return handle.name

    def test_draft_round_trips_exactly(self):
        path = self.path()
        notify.save_draft(issue(), path)
        loaded = notify.load_draft(path, now=at(2026, 11, 22, 9))
        self.assertEqual(newsletter.html(loaded, "Dr. Bott"), newsletter.html(issue(), "Dr. Bott"))
        self.assertEqual(loaded.comic.image, b"PNGDATA")

    def test_round_runs_until_tuesday_midnight_copenhagen(self):
        path = self.path()
        notify.save_draft(issue(), path)  # a round started Sunday 22 Nov
        notify.load_draft(path, now=at(2026, 11, 23, 23, 59))
        with self.assertRaises(SystemExit):
            notify.load_draft(path, now=at(2026, 11, 24, 0, 0))

    def test_round_deadline_is_the_next_tuesday(self):
        for started, tuesday in ((22, 24), (23, 24), (24, 1), (28, 1)):  # Sun, Mon, Tue, Sat
            deadline = notify.round_deadline(date(2026, 11, started))
            self.assertEqual((deadline.weekday(), deadline.day, deadline.hour), (1, tuesday, 0))

    def test_minimal_issue_has_only_stock_and_papers(self):
        bare = issue(words=newsletter.MINIMAL_WORDS)
        bare.comic = bare.joke = None
        html, text = newsletter.html(bare, "Dr. Bott"), newsletter.text(bare, "Dr. Bott")
        self.assertIn("AI-fred is not here today, but", html)
        self.assertIn("ML papers of the week", html)
        self.assertNotIn(">xkcd<", html)
        self.assertNotIn("Joke of the week", html)
        self.assertIn("— The newsletter", text)
        self.assertNotIn("— AI-fred", text)

    def test_preview_note_is_shown(self):
        text, html = notify.preview_banner("Hi", newsletter.html(issue(), "x"), None,
                                           "Draft 2 of 4.")
        self.assertIn("Draft 2 of 4.", text)
        self.assertIn("Draft 2 of 4.", html)

    def test_preview_is_marked_and_links_to_review(self):
        text, html = notify.preview_banner("Hi", newsletter.html(issue(), "x"),
                                           "https://github.com/o/r/actions/runs/1")
        self.assertTrue(text.startswith("[PREVIEW"))
        self.assertIn("actions/runs/1", text)
        self.assertRegex(html, r'<body[^>]*><div[^>]*><b>PREVIEW</b>.*href="https://github.com/o/r/actions/runs/1"')

    def test_preview_needs_to(self):
        with self.assertRaises(SystemExit):
            notify.main(["--save-draft", "x.pickle"])


if __name__ == "__main__":
    unittest.main()

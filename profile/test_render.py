"""Focused renderer regression tests; run python -m unittest discover -s profile."""

import base64
import datetime as dt
import io
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from fontTools.ttLib import TTFont

import render

SVG = {"s": "http://www.w3.org/2000/svg"}


class CalendarTests(unittest.TestCase):
    def test_calendar_is_sunday_first_and_keeps_real_dates(self):
        today = dt.date(2026, 12, 7)
        with patch.object(render, "TODAY", today):
            start, grid = render.calendar_grid({"days": [
                {"date": today.isoformat(), "contributionCount": 17},
            ]})
        self.assertEqual(len(grid), 53)
        self.assertTrue(all(len(column) == 7 for column in grid))
        self.assertEqual(start.weekday(), 6)
        self.assertEqual(grid[-1][1]["date"], today)
        self.assertEqual(grid[-1][1]["count"], 17)
        self.assertTrue(grid[-1][1]["available"])
        self.assertFalse(grid[0][0]["available"])
        self.assertEqual(grid[-1][-1]["date"], today + dt.timedelta(days=5))

    def test_current_streak_allows_unfinished_today_and_breaks_on_gaps(self):
        today = dt.date(2026, 12, 7)
        days = [{"date": str(today-dt.timedelta(days=i)), "contributionCount": count}
                for i, count in [(0, 0), (1, 3), (2, 1), (3, 0), (4, 8), (5, 2), (6, 4)]]
        with patch.object(render, "TODAY", today):
            current, current_range, longest, best = render.streak_values(days)
        self.assertEqual((current, longest), (2, 3))
        self.assertEqual(current_range, (today-dt.timedelta(days=2), today-dt.timedelta(days=1)))
        self.assertEqual(best, (today-dt.timedelta(days=6), today-dt.timedelta(days=4)))

    def test_empty_streak_is_not_invented(self):
        self.assertEqual(render.streak_values([]), (0, None, 0, None))
        with patch.object(render, "TODAY", dt.date(2026, 12, 7)):
            self.assertEqual(render.streak_values([
                {"date": "2026-12-01", "contributionCount": 1},
                {"date": "2026-12-05", "contributionCount": 1},
            ])[2], 1)


class SourceTests(unittest.TestCase):
    def test_achievement_assets_and_separate_tier_labels(self):
        parser = render.AchievementParser()
        parser.feed("""
        <a href="/bob?achievement=pull-shark&amp;tab=achievements">
        <img src="https://github.githubassets.com/assets/pull-shark-silver-abc.png"
             alt="Achievement: Pull Shark" class="achievement-badge-sidebar">
        <span class="Label achievement-tier-label">x3</span></a>
        <summary><img src="https://github.githubassets.com/assets/pair-extraordinaire.png"
             alt="Achievement: Pair Extraordinaire" class="achievement-badge-card">
        <span class="achievement-tier-label">x2</span></summary>
        """)
        self.assertEqual(list(parser.badges.values()),
                         [{"name": "Pull Shark", "tier": 3},
                          {"name": "Pair Extraordinaire", "tier": 2}])

    def test_missing_token_omits_metrics_not_fake_counts(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(render, "fetch") as fetch:
            self.assertIsNone(render.github_data())
            fetch.assert_not_called()

    def test_repository_pagination_sums_all_bytes_and_stars(self):
        user = {
            "name": "Bob", "createdAt": "2013-11-23T00:00:00Z",
            "followers": {"totalCount": 5}, "repositories": {"totalCount": 2},
            "pullRequests": {"totalCount": 6}, "issues": {"totalCount": 7},
            "repositoriesContributedTo": {"totalCount": 8},
            "contributionsCollection": {
                "totalCommitContributions": 9,
                "contributionCalendar": {"totalContributions": 10, "weeks": [
                    {"contributionDays": [{"date": "2026-12-07", "contributionCount": 10}]},
                ]},
            },
        }

        def page(stars, size, more):
            return {"repositories": {
                "pageInfo": {"hasNextPage": more, "endCursor": "next"},
                "nodes": [{"stargazerCount": stars, "languages": {
                    "totalCount": 1, "edges": [{"size": size, "node": {"name": "TypeScript"}}],
                }}],
            }}

        with patch.dict(os.environ, {"GITHUB_TOKEN": "test", "SAMPLE": "0"}), \
                patch.object(render, "query_api", side_effect=[user, page(3, 100, True),
                                                               page(4, 250, False)]) as query:
            data = render.github_data()
        self.assertFalse(data["sample"])
        self.assertEqual((data["stars"], data["languages"]), (7, {"TypeScript": 350}))
        self.assertEqual(query.call_args_list[-1].args[1]["cursor"], "next")

    def test_failed_refresh_leaves_previous_files_unchanged(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(render, "OUT", Path(folder)):
            old = Path(folder) / "04-stats.svg"
            old.write_text("last verified card")
            with patch.object(render, "github_data", return_value=None), \
                    patch.object(render, "achievements", return_value=([], False)), \
                    patch.object(render, "avatar", return_value=(None, False)):
                with self.assertRaisesRegex(RuntimeError, "Existing cards unchanged"):
                    render.main()
            self.assertEqual(old.read_text(), "last verified card")
            self.assertEqual(len(list(Path(folder).iterdir())), 1)


class SvgTests(unittest.TestCase):
    def test_exact_font_subsets_escaping_and_widths(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(render, "OUT", Path(folder)):
            card = render.Card("text.svg", 200, "A & B")
            value = "A & B < C"
            card.add(card.text(25, 50, value, 20, weight=800))
            card.add(card.text(25, 80, "123 / x", 14, mono=True))
            card.save()
            source = (Path(folder) / "text.svg").read_text()
        self.assertIn("A &amp; B &lt; C", source)
        root = ET.fromstring(source)
        embedded = re.findall(r"base64,([A-Za-z0-9+/=]+)", root.find("s:style", SVG).text)
        self.assertEqual(len(embedded), 2)
        for encoded, expected in zip(embedded, [value, "123 / x"]):
            font = TTFont(io.BytesIO(base64.b64decode(encoded)))
            self.assertEqual(set(font.getBestCmap()), {ord(c) for c in expected})
        font = render.FONTS[("bricolage-grotesque", 800)]
        expected_width = sum(font["hmtx"].metrics[font.getBestCmap()[ord(c)]][0] for c in value)
        self.assertAlmostEqual(render.text_width(value, 20, weight=800),
                               expected_width*20/font["head"].unitsPerEm)

    def test_static_render_has_no_smil_or_keyframes_and_all_cards_exist(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(render, "OUT", Path(folder)), patch.object(render, "STATIC", True), \
                patch.dict(os.environ, {"SAMPLE": "1"}), patch.object(render, "readme") as readme:
            render.main()
            files = sorted(Path(folder).glob("*.svg"))
            self.assertEqual(len(files), 26)
            for file in files:
                root = ET.parse(file).getroot()
                self.assertIsNone(root.find(".//s:animate", SVG), file.name)
                self.assertIsNone(root.find(".//s:animateTransform", SVG), file.name)
                self.assertIsNone(root.find(".//s:animateMotion", SVG), file.name)
                self.assertIsNone(root.find(".//s:script", SVG), file.name)
                self.assertIsNone(root.find(".//s:foreignObject", SVG), file.name)
                self.assertNotIn("@keyframes", root.find("s:style", SVG).text, file.name)
                for image in root.findall(".//s:image", SVG):
                    self.assertTrue(image.attrib["href"].startswith("data:"), file.name)
                expected = {}
                for text in root.findall(".//s:text", SVG):
                    key = (text.attrib["font-family"], text.attrib["font-weight"])
                    expected.setdefault(key, set()).update(ord(c) for c in "".join(text.itertext()))
                fonts = re.findall(r"font-family:([^;]+);font-weight:(\d+);src:url\(data:font/woff;base64,([A-Za-z0-9+/=]+)",
                                   root.find("s:style", SVG).text)
                for family, weight, encoded in fonts:
                    font = TTFont(io.BytesIO(base64.b64decode(encoded)))
                    self.assertEqual(set(font.getBestCmap()), expected[(family, weight)], file.name)
            readme.assert_called_once_with(True, True)

    def test_all_tetris_columns_share_a_clear_and_reset_frame(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(render, "OUT", Path(folder)):
            render.tetris(render.sample_data())
            root = ET.parse(Path(folder) / "07-contribution-tetris.svg").getroot()
        css = root.find("s:style", SVG).text
        self.assertEqual(css.count("86%{opacity:0;transform:translateY(0) scale(1.6)}"), 53)
        self.assertEqual(len(root.findall('.//s:g[@class="cell col0"]/s:rect', SVG)), 7)
        for animation in root.findall(".//s:animateTransform[@keyTimes]", SVG):
            times = [float(t) for t in animation.attrib["keyTimes"].split(";")]
            self.assertEqual(len(times), len(animation.attrib["values"].split(";")))
            self.assertEqual(times, sorted(times))
            self.assertEqual((times[0], times[-1]), (0, 1))

    def test_unknown_glyph_fails_explicitly_instead_of_bad_layout(self):
        with self.assertRaisesRegex(ValueError, "no glyphs"):
            render.text_width("\U0001f600")


if __name__ == "__main__":
    unittest.main()

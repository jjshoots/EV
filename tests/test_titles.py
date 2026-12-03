"""Tests of ev/titles.py: the short title of a project or an item, built in code."""
import unittest

from ev import titles

# Two real requests (items item-3 and item-4 of the owner's state, 2026-12-03), cut after their first lines.
ITEM_3 = ("Hey EV, get up to speed with wilson’s branch on stt (wilson/stt_eval*). The premise is that open source "
          "STT models don’t beat elevenlabs models on Indonesian. My question: is this because elevenlabs is doing "
          "additional input data preprocessing that we are not aware of?")
ITEM_4 = ("Hey EV, look at this thread: <https://eluve.slack.com/archives/C06EG51SXRD/p1796326010947399|"
          "https://eluve.slack.com/archives/C06EG51SXRD/p1796326010947399>\n\nExplore translation models for Siloam "
          "notes. Budget is $5. Let me know if you understand the ask before proceeding with research.")
CFG = {"gates": [{"kind": "slack", "channel": "C1", "mention": "Hey EV"}]}


class Clean(unittest.TestCase):
    def test_one_line_stripped_and_no_control_characters(self) -> None:
        self.assertEqual(titles.clean("  Tide\ttables\n of the\x07 north​ pier \r\n"), "Tide tables of the north pier")

    def test_nothing_left_is_empty(self) -> None:
        for value in ("", "   \n\t", "\x00\x01", None, 7, ["a"]):
            self.assertEqual(titles.clean(value), "", value)

    def test_at_most_60_characters_cut_on_a_word_boundary(self) -> None:
        text = "Measure the late tide at the north pier against the gauge readings of last year"
        out = titles.clean(text)
        self.assertLessEqual(len(out), 60)
        self.assertEqual(out, "Measure the late tide at the north pier against the gauge…")
        self.assertTrue(text.startswith(out[:-1]))

    def test_a_title_of_60_characters_is_kept_whole(self) -> None:
        self.assertEqual(titles.clean("x" * 60), "x" * 60)
        self.assertEqual(titles.clean("x" * 61), "x" * 59 + "…")

    def test_html_looking_text_stays_text(self) -> None:
        self.assertEqual(titles.clean("<b>Tides</b> & <script>x</script>"), "<b>Tides</b> & <script>x</script>")


class Fallback(unittest.TestCase):
    def test_real_item_4_skips_the_link_sentence(self) -> None:
        self.assertEqual(titles.fallback(ITEM_4, "Hey EV"), "Explore translation models for Siloam notes")

    def test_real_item_3_is_cut_at_60_on_a_word_boundary(self) -> None:
        out = titles.fallback(ITEM_3, "Hey EV")
        self.assertEqual(out, "Get up to speed with wilson’s branch on stt…")
        self.assertLessEqual(len(out), 60)

    def test_the_mention_is_stripped_case_insensitive_with_its_comma_colon_or_space(self) -> None:
        for text in ("Hey EV, check the tide tables.", "hey ev: check the tide tables.", "HEY EV check the tide tables.",
                     "  Hey EV ,check the tide tables."):
            self.assertEqual(titles.fallback(text, "Hey EV"), "Check the tide tables", text)

    def test_a_mention_inside_the_text_is_kept(self) -> None:
        self.assertEqual(titles.fallback("Ask Hey EV about the tide tables.", "Hey EV"), "Ask Hey EV about the tide tables")

    def test_no_mention_configured_keeps_the_text(self) -> None:
        self.assertEqual(titles.fallback("Hey EV, check the tide tables.", ""), "Hey EV, check the tide tables")

    def test_slack_link_markup_gives_its_label_and_a_bare_url_is_dropped(self) -> None:
        self.assertEqual(titles.fallback("Read <https://example.org/t|the tide report> again today."),
                         "Read the tide report again today")
        self.assertEqual(titles.fallback("Read https://example.org/t again for the north pier."),
                         "Read again for the north pier")
        self.assertEqual(titles.fallback("Ping <@U0001> about the tide tables please."), "Ping about the tide tables please")

    def test_a_short_first_sentence_is_skipped(self) -> None:
        self.assertEqual(titles.fallback("Quick one. Is the north pier table still right?"),
                         "Is the north pier table still right?")
        self.assertEqual(titles.fallback("look at this thread: <https://example.org/x>\nWhy is the tide late?"),
                         "Why is the tide late?")

    def test_no_sentence_of_three_words_gives_empty(self) -> None:
        self.assertEqual(titles.fallback("Hey EV, <https://example.org/x>", "Hey EV"), "")
        self.assertEqual(titles.fallback("Tides?"), "")
        self.assertEqual(titles.fallback(None), "")


class TitleOf(unittest.TestCase):
    def test_the_project_title_wins_cleaned(self) -> None:
        self.assertEqual(titles.title_of({"id": "p1", "title": " Tide\ntables "}, {"text": ITEM_4}, CFG), "Tide tables")

    def test_no_title_builds_one_from_the_item_with_the_gate_mention(self) -> None:
        self.assertEqual(titles.title_of({"id": "p2", "title": ""}, {"id": "item-4", "text": ITEM_4}, CFG),
                         "Explore translation models for Siloam notes")

    def test_never_empty(self) -> None:
        self.assertEqual(titles.title_of({"id": "p9"}, None, CFG), "p9")
        self.assertEqual(titles.title_of({"id": "p9", "question": "Hey EV, why is the tide late?"}, {"text": "x"}, CFG),
                         "Why is the tide late?")
        self.assertTrue(titles.title_of(None, None, None))


if __name__ == "__main__":
    unittest.main()

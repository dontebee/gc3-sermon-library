"""Tests for sermon_clip_ad.py. Run: python -m unittest discover -s tests

No network, no database, no model: the Supabase client is a small fake.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sermon_clip_ad as sca  # noqa: E402

# A trimmed YouTube auto-caption file: each line appears once with word
# timings and again plain as the rolled-up line above the next.
VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.869 align:start position:0%

you<00:00:00.320><c> can't</c><00:00:00.640><c> outrun</c><00:00:01.200><c> what</c>

00:00:02.869 --> 00:00:02.879 align:start position:0%
you can't outrun what


00:00:02.879 --> 00:00:05.000 align:start position:0%
you can't outrun what
you<00:00:03.000><c> won't</c><00:00:03.400><c> face</c><00:00:04.000><c> [Music]</c>

00:00:05.000 --> 00:00:05.010 align:start position:0%
you won't face [Music]

"""

PLAIN_VTT = """WEBVTT

00:00:01.000 --> 00:00:03.000
hello there friends

00:00:03.000 --> 00:00:05.000
hello there friends
welcome home
"""


def words_every(n, step=0.5, start=0.0, text="word"):
    return [{"w": f"{text}{i}", "start": start + i * step, "end": start + i * step + step}
            for i in range(n)]


class VttParsing(unittest.TestCase):
    def test_word_timings(self):
        words = sca.parse_vtt_words(VTT)
        self.assertEqual([w["w"] for w in words],
                         ["you", "can't", "outrun", "what", "you", "won't", "face"])
        self.assertEqual(words[0]["start"], 0.0)
        self.assertEqual(words[1]["start"], 0.32)
        self.assertEqual(words[0]["end"], 0.32)          # ends where the next begins
        self.assertEqual(words[3]["end"], 2.869)          # last in cue ends with the cue
        self.assertEqual(words[4]["start"], 2.879)        # untagged first word = cue start
        self.assertEqual(words[-1]["start"], 3.4)
        self.assertLessEqual(words[-1]["end"], 5.0)       # [Music] dropped

    def test_cue_level_fallback(self):
        words = sca.parse_vtt_words(PLAIN_VTT)
        self.assertEqual([w["w"] for w in words], ["hello", "there", "friends", "welcome", "home"])
        self.assertAlmostEqual(words[1]["start"], 1.0 + 2.0 / 3, places=3)
        self.assertEqual(words[3]["start"], 3.0)          # the repeat line is not re-read
        self.assertAlmostEqual(words[4]["start"], 4.0, places=3)


class LinesAndSnapping(unittest.TestCase):
    def setUp(self):
        # 200 words, half a second apart, with a 2 second pause after word 49
        ws = words_every(200)
        for w in ws[50:]:
            w["start"] += 2.0
            w["end"] += 2.0
        self.lines = sca.build_lines(ws, "A")
        self.index = sca.index_lines({"A": self.lines})

    def test_lines_break_on_pause_and_size(self):
        self.assertEqual(self.lines[0]["id"], "A0001")
        self.assertTrue(all(len(ln["words"]) <= 12 for ln in self.lines))
        # the pause forces a boundary right after word 49
        ends = [ln["words"][-1]["w"] for ln in self.lines]
        self.assertIn("word49", ends)

    def test_line_ids_map_to_word_times_with_pad(self):
        a, b = self.lines[0], self.lines[7]
        clip, errors = sca.clip_from_lines(self.index, a["id"], b["id"])
        self.assertEqual(errors, [])
        self.assertEqual(clip["start"], 0.0)              # pad clamps at zero
        self.assertAlmostEqual(clip["end"], b["words"][-1]["end"] + sca.PAD, places=3)
        self.assertEqual(clip["words"][0]["w"], "word0")
        self.assertEqual(clip["words"][-1], b["words"][-1])

    def test_pad_before_first_word(self):
        a = self.lines[2]
        clip, _ = sca.clip_from_lines(self.index, a["id"], self.lines[-1]["id"])
        self.assertAlmostEqual(clip["start"], a["words"][0]["start"] - sca.PAD, places=3)

    def test_too_short_and_bad_ids(self):
        _, errors = sca.clip_from_lines(self.index, "A0001", "A0002")
        self.assertTrue(any("must be 30 to 90" in e for e in errors))
        _, errors = sca.clip_from_lines(self.index, "A0009", "A0001")
        self.assertTrue(errors)
        _, errors = sca.clip_from_lines(self.index, "Z0001", "A0002")
        self.assertTrue(errors)

    def test_too_long(self):
        _, errors = sca.clip_from_lines(self.index, "A0001", self.lines[-1]["id"])
        self.assertTrue(any("must be 30 to 90" in e for e in errors))   # ~101 s


class CopyLint(unittest.TestCase):
    GOOD = {"headline": "Face what you keep running from",
            "long_headline": "A Sunday word from GodChasers Church in San Antonio",
            "description": "Pastor Donte Banks on why running never gets you free."}

    def lint(self, **over):
        return sca.lint_ad_copy({**self.GOOD, **over})

    def test_clean(self):
        self.assertEqual(self.lint(), [])

    def test_caps(self):
        self.assertTrue(any("ALL CAPS" in p for p in self.lint(headline="Face what you RUN from")))
        self.assertEqual(self.lint(headline="Sunday at GC3 in San Antonio"), [])

    def test_em_dash(self):
        self.assertTrue(any("dash" in p for p in self.lint(description="Run less — face more.")))

    def test_banned_words(self):
        self.assertTrue(any("dropped" in p for p in self.lint(headline="New word dropped Sunday")))
        self.assertTrue(any("divine" in p for p in self.lint(long_headline="A divine reset")))

    def test_lengths(self):
        self.assertTrue(any("limit 40" in p for p in self.lint(headline="x" * 41)))
        self.assertTrue(any("limit 90" in p for p in self.lint(description="y" * 91)))
        self.assertEqual(self.lint(headline="x" * 40), [])

    def test_exclamation_and_tone(self):
        self.assertTrue(any("exclamation" in p for p in self.lint(headline="Face it!")))
        self.assertTrue(any("press release" in p for p in self.lint(long_headline="Join us this Sunday")))
        self.assertTrue(any("about the viewer" in p for p in self.lint(description="You are struggling and alone.")))
        self.assertTrue(any("about the viewer" in p for p in self.lint(description="Are you lonely tonight?")))

    def test_empty(self):
        self.assertTrue(any("empty" in p for p in self.lint(headline="")))


class Validation(unittest.TestCase):
    def test_hook_must_match_opening(self):
        ws = [{"w": w, "start": i * 0.5, "end": i * 0.5 + 0.5}
              for i, w in enumerate(("you can't outrun what you won't face " * 15).split())]
        lines = sca.build_lines(ws, "A")
        idx = sca.index_lines({"A": lines})
        pick = {**CopyLint.GOOD, "start_line": "A0001", "end_line": lines[-1]["id"],
                "hook": "You can't outrun what you won't face.", "reason": "True outside church."}
        clip, errors = sca.validate_pick(pick, idx)
        self.assertEqual(errors, [], errors)
        _, errors = sca.validate_pick({**pick, "hook": "Turn with me to John"}, idx)
        self.assertTrue(any("hook" in e for e in errors))

    def test_retry_then_give_up(self):
        lines = sca.build_lines(words_every(100), "A")
        calls = []

        def bad(prompt, model, key):
            calls.append(prompt)
            return {"start_line": "A0001", "end_line": "A0002"}

        pick, clip, errors = sca.choose_clip({"A": {"title": "t", "preached_date": "2026-12-13"}},
                                             {"A": lines}, "m", "k", ask=bad)
        self.assertEqual(len(calls), 2)
        self.assertIn("rejected", calls[1])
        self.assertIsNone(clip)
        self.assertTrue(errors)


class SundayMoments(unittest.TestCase):
    """The same pick names up to four more moments for the content page."""

    def setUp(self):
        # 600 words, half a second each: five minutes of one service.
        self.lines = sca.build_lines(words_every(600), "A")
        self.idx = sca.index_lines({"A": self.lines})
        self.ad, _ = sca.clip_from_lines(self.idx, self.lines[0]["id"], self.at(40))

    def at(self, seconds):
        """The id of the line that starts nearest this second."""
        return min(self.lines, key=lambda ln: abs(ln["start"] - seconds))["id"]

    def first_word(self, line_id):
        return self.idx["_lines"]["A"][self.idx[line_id]["pos"]]["words"][0]["w"]

    def moment(self, a, b, **over):
        start = self.at(a)
        return {"start_line": start, "end_line": self.at(b),
                "hook": self.first_word(start), "reason": "It lands.", **over}

    def test_keeps_good_moments_best_first(self):
        pick = {"more": [self.moment(60, 110), self.moment(130, 180), self.moment(200, 250)]}
        kept, dropped = sca.extra_moments(pick, self.idx, self.ad)
        self.assertEqual(dropped, [])
        self.assertEqual(len(kept), 3)
        self.assertLess(kept[0][1]["start"], kept[1][1]["start"])

    def test_drops_overlap_with_the_ad_and_each_other(self):
        pick = {"more": [self.moment(20, 70), self.moment(100, 150), self.moment(120, 170)]}
        kept, dropped = sca.extra_moments(pick, self.idx, self.ad)
        self.assertEqual(len(kept), 1)
        self.assertTrue(any("overlaps the ad" in d for d in dropped))
        self.assertTrue(any("overlaps another" in d for d in dropped))

    def test_drops_wrong_length_and_wrong_hook(self):
        pick = {"more": [self.moment(60, 75), self.moment(130, 180, hook="Turn with me")]}
        kept, dropped = sca.extra_moments(pick, self.idx, self.ad)
        self.assertEqual(kept, [])
        self.assertEqual(len(dropped), 2)

    def test_at_most_four_more(self):
        pick = {"more": [self.moment(50 + i * 45, 85 + i * 45) for i in range(6)]}
        kept, _ = sca.extra_moments(pick, self.idx, self.ad)
        self.assertLessEqual(len(kept), 4)

    def test_no_more_is_fine(self):
        self.assertEqual(sca.extra_moments({}, self.idx, self.ad), ([], []))

    def test_caption_is_the_hook_word_for_word(self):
        row = sca.moment_row(2, {"id": 7, "youtube_video_id": "v", "preached_date": "2026-12-13"},
                             self.ad, "They left. He didn't leave.", "r", "p.mp4", "m")
        self.assertEqual(row["caption"], "They left. He didn't leave.")
        self.assertFalse(row["is_ad"])
        self.assertTrue(sca.moment_row(1, {"youtube_video_id": "v", "preached_date": "2026-12-13"},
                                       self.ad, "h", "r", "p", "m")["is_ad"])

    def test_moments_have_their_own_switch(self):
        self.assertFalse(sca.switch_is_on(FakeClient([{"value": "on"}]), "x") is None)
        self.assertEqual(sca.MOMENTS_SWITCH, "sermon_clip_moments")


class FakeQuery:
    def __init__(self, data=None, boom=False):
        self.data, self.boom = data, boom

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        if self.boom:
            raise RuntimeError("unreachable")
        return self


class FakeClient:
    def __init__(self, data=None, boom=False):
        self.q = FakeQuery(data, boom)

    def table(self, name):
        return self.q


class Switch(unittest.TestCase):
    def test_on(self):
        self.assertTrue(sca.switch_is_on(FakeClient([{"value": "on"}])))

    def test_off_missing_or_unreachable(self):
        self.assertFalse(sca.switch_is_on(FakeClient([{"value": "off"}])))
        self.assertFalse(sca.switch_is_on(FakeClient([{"value": "On"}])))
        self.assertFalse(sca.switch_is_on(FakeClient([])))
        self.assertFalse(sca.switch_is_on(FakeClient(boom=True)))
        self.assertFalse(sca.switch_is_on(None))

    def test_main_does_no_work_when_off(self):
        touched = []
        saved = (sca.connect, sca.this_weeks_services, sca.fetch_captions)
        try:
            sca.connect = lambda: FakeClient([])
            sca.this_weeks_services = lambda *a, **k: touched.append("sermons")
            sca.fetch_captions = lambda *a, **k: touched.append("captions")
            self.assertEqual(sca.main(), 0)
            sca.connect = lambda: None
            self.assertEqual(sca.main(), 0)
        finally:
            sca.connect, sca.this_weeks_services, sca.fetch_captions = saved
        self.assertEqual(touched, [])


class Services(unittest.TestCase):
    def test_sunday_pd_no_mmm(self):
        rows = [
            {"id": 1, "youtube_video_id": "a", "title": "#MMM Monday", "preached_date": "2026-12-14", "speaker": "PD", "duration_seconds": 900},
            {"id": 2, "youtube_video_id": "b", "title": "9:19 Service", "preached_date": "2026-12-13", "speaker": "PD", "duration_seconds": 2400},
            {"id": 3, "youtube_video_id": "c", "title": "11:30 AM Service", "preached_date": "2026-12-13", "speaker": "PD", "duration_seconds": 5700},
            {"id": 4, "youtube_video_id": "d", "title": "Guest At GodChasers", "preached_date": "2026-12-13", "speaker": "Jane Doe", "duration_seconds": 5000},
            {"id": 5, "youtube_video_id": "e", "title": "Wednesday", "preached_date": "2026-12-09", "speaker": "PD", "duration_seconds": 3000},
        ]
        got = sca.pick_sunday(rows)
        self.assertEqual([r["youtube_video_id"] for r in got], ["c", "b"])
        self.assertEqual(sca.pick_sunday([rows[0], rows[4]]), [])


class Captions(unittest.TestCase):
    def test_chunks_are_two_to_five_words(self):
        chunks = sca.chunk_words(words_every(23, text="w"))
        self.assertTrue(all(2 <= len(c) <= 5 for c in chunks), [len(c) for c in chunks])

    def test_ass_has_events_inside_duration(self):
        ass = sca.build_ass(words_every(20), 10.0, 1920, 1080, 66, 2, 80)
        self.assertIn("Playfair Display Medium", ass)
        self.assertGreater(ass.count("Dialogue:"), 3)


if __name__ == "__main__":
    unittest.main()

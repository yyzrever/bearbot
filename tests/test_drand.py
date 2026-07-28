import asyncio
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import drand as gu
from utils.proof_page import draw_label

RANDOMNESS = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
ENTRANTS   = [500, 100, 400, 200, 300]


class RoundMathTests(unittest.TestCase):
    def test_round_one_publishes_at_genesis(self):
        self.assertEqual(gu.round_available_at(1), gu.DRAND_GENESIS)
        self.assertEqual(gu.round_for_timestamp(gu.DRAND_GENESIS), 1)

    def test_round_two_publishes_one_period_later(self):
        self.assertEqual(gu.round_available_at(2), gu.DRAND_GENESIS + gu.DRAND_PERIOD)
        self.assertEqual(gu.round_for_timestamp(gu.DRAND_GENESIS + 1), 2)


    def test_round_never_below_one(self):
        self.assertEqual(gu.round_for_timestamp(gu.DRAND_GENESIS - 1000), 1)

    def test_round_matches_available_at(self):
        for round_no in (1, 2, 12345, 987654321):
            ts = gu.round_available_at(round_no)
            self.assertEqual(gu.round_for_timestamp(ts), round_no)

    def test_draw_round_skips_a_full_round(self):
        for offset in range(0, 60):
            ts       = gu.DRAND_GENESIS + 100_000 + offset
            round_no = gu.draw_round(ts)
            self.assertGreaterEqual(round_no, gu.round_for_timestamp(ts) + 1)

    def test_draw_round_always_leaves_minimum_margin(self):
        for offset in range(0, 60):
            ts     = gu.DRAND_GENESIS + 100_000 + offset
            margin = gu.round_available_at(gu.draw_round(ts)) - ts
            self.assertGreaterEqual(margin, gu.MIN_COMMIT_MARGIN)

    def test_draw_round_is_never_more_than_one_period_past_the_margin(self):
        for offset in range(0, 60):
            ts     = gu.DRAND_GENESIS + 100_000 + offset
            margin = gu.round_available_at(gu.draw_round(ts)) - ts
            self.assertLessEqual(margin, gu.MIN_COMMIT_MARGIN + gu.DRAND_PERIOD)

    def test_draw_round_target_is_unpublished_at_close(self):
        for offset in range(0, 60):
            ts = gu.DRAND_GENESIS + 100_000 + offset
            self.assertGreater(gu.round_available_at(gu.draw_round(ts)), ts)

    def test_draw_round_is_unpublished_even_with_no_margin(self):
        for margin in (0, 1, 2, 3):
            for offset in range(0, 120):
                ts = gu.DRAND_GENESIS + offset
                self.assertGreater(
                    gu.round_available_at(gu.draw_round(ts, min_margin=margin)),
                    ts,
                    f"published round selected at margin={margin} offset={offset}",
                )


class EntrantHashTests(unittest.TestCase):
    def test_order_does_not_matter(self):
        self.assertEqual(gu.entrant_hash(ENTRANTS), gu.entrant_hash(reversed(ENTRANTS)))

    def test_string_is_sorted_ascending(self):
        self.assertEqual(gu.entrant_string(ENTRANTS), "100,200,300,400,500")

    def test_duplicates_collapse(self):
        self.assertEqual(gu.entrant_string([1, 1, 2]), "1,2")

    def test_known_hash(self):
        self.assertEqual(
            gu.entrant_hash([1, 2, 3]),
            "8a6ae15122001229edb8866f56e342af12ae8187203c3e3b33931743e7c0c48d",
        )

    def test_parse_id_list(self):
        self.assertEqual(gu.parse_id_list("1,2,3"), [1, 2, 3])
        self.assertEqual(gu.parse_id_list(""), [])
        self.assertEqual(gu.parse_id_list(None), [])


class WinnerSelectionTests(unittest.TestCase):
    def test_deterministic_and_exact(self):
        first = gu.select_winners(RANDOMNESS, ENTRANTS, 2)
        self.assertEqual(first, gu.select_winners(RANDOMNESS, ENTRANTS, 2))
        self.assertEqual(first, [400, 100])

    def test_no_duplicate_winners(self):
        picks = gu.select_winners(RANDOMNESS, ENTRANTS, 5)
        self.assertEqual(sorted(picks), sorted(ENTRANTS))

    def test_count_capped_by_pool(self):
        self.assertEqual(len(gu.select_winners(RANDOMNESS, [1, 2], 10)), 2)

    def test_input_order_irrelevant(self):
        self.assertEqual(
            gu.select_winners(RANDOMNESS, ENTRANTS, 3),
            gu.select_winners(RANDOMNESS, list(reversed(ENTRANTS)), 3),
        )

    def test_exclusion_removes_previous_winners(self):
        previous = gu.select_winners(RANDOMNESS, ENTRANTS, 2)
        rerolled = gu.select_winners(RANDOMNESS, ENTRANTS, 2, exclude=previous)
        self.assertFalse(set(previous) & set(rerolled))

    def test_steps_agree_with_select_winners(self):
        steps = gu.draw_steps(RANDOMNESS, ENTRANTS, 3)
        self.assertEqual([s["winner"] for s in steps], gu.select_winners(RANDOMNESS, ENTRANTS, 3))

    def test_step_arithmetic_is_reproducible_by_hand(self):
        import hashlib

        for step in gu.draw_steps(RANDOMNESS, ENTRANTS, 3):
            self.assertEqual(step["digest"], hashlib.sha256(step["preimage"].encode()).hexdigest())
            self.assertEqual(step["integer"], str(int(step["digest"], 16)))
            self.assertEqual(step["index"], int(step["integer"]) % step["pool_size"])
            self.assertEqual(step["winner"], step["pool"][step["index"]])

    def test_pool_shrinks_and_excludes_prior_winners(self):
        steps = gu.draw_steps(RANDOMNESS, ENTRANTS, 3)
        for n, step in enumerate(steps):
            self.assertEqual(step["pool_size"], len(ENTRANTS) - n)
            for earlier in steps[:n]:
                self.assertNotIn(earlier["winner"], step["pool"])

    def test_preimage_shape(self):
        step = gu.draw_steps(RANDOMNESS, ENTRANTS, 1)[0]
        self.assertEqual(step["preimage"], f"{RANDOMNESS}:100,200,300,400,500:0")

    def test_different_randomness_changes_outcome(self):
        other = "f" * 64
        self.assertNotEqual(
            gu.select_winners(RANDOMNESS, ENTRANTS, 1),
            gu.select_winners(other, ENTRANTS, 1),
        )


class SnippetTests(unittest.TestCase):
    def _run(self, snippet: str) -> str:
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exec(compile(snippet, "snippet", "exec"), {})
        return buffer.getvalue()

    def test_single_draw_reproduces_winner(self):
        label = draw_label(0, 0, 1)
        out   = self._run(gu.page_snippet(ENTRANTS, [(RANDOMNESS, [label], [])]))
        step  = gu.draw_steps(RANDOMNESS, ENTRANTS, 1)[0]
        self.assertIn(
            f"{label}  entries={step['pool_size']}  index={step['index']}  winner={step['winner']}",
            out,
        )

    def test_multi_winner_reproduces_every_step(self):
        labels = [draw_label(0, i, 3) for i in range(3)]
        out    = self._run(gu.page_snippet(ENTRANTS, [(RANDOMNESS, labels, [])]))
        for label, step in zip(labels, gu.draw_steps(RANDOMNESS, ENTRANTS, 3), strict=True):
            self.assertIn(
                f"{label}  entries={step['pool_size']}  index={step['index']}  winner={step['winner']}",
                out,
            )

    def test_reroll_round_honours_exclusions(self):
        excluded = gu.select_winners(RANDOMNESS, ENTRANTS, 2)
        other    = "b" * 64
        reroll_l = draw_label(1, 0, 1)
        out      = self._run(gu.page_snippet(ENTRANTS, [
            (RANDOMNESS, [draw_label(0, 0, 1)], []),
            (other, [reroll_l], excluded),
        ]))
        reroll = gu.draw_steps(other, ENTRANTS, 1, excluded)[0]
        self.assertIn(f"winner={reroll['winner']}", out)
        self.assertNotIn(f"winner={excluded[0]}", out.split(reroll_l)[1])


class LabelTests(unittest.TestCase):
    def test_giveaway_labels(self):
        self.assertEqual(draw_label(0, 0, 1), "giveaway winner")
        self.assertEqual(
            [draw_label(0, i, 3) for i in range(3)],
            ["giveaway winner 1", "giveaway winner 2", "giveaway winner 3"],
        )

    def test_reroll_labels(self):
        self.assertEqual(draw_label(1, 0, 1), "reroll 1 winner")
        self.assertEqual(
            [draw_label(2, i, 2) for i in range(2)],
            ["reroll 2 winner 1", "reroll 2 winner 2"],
        )

    def test_no_ambiguous_dotted_labels(self):
        for attempt in range(3):
            for total in (1, 3):
                for i in range(total):
                    self.assertNotIn(".", draw_label(attempt, i, total))

    def test_snippet_uses_full_committed_list_as_base(self):
        snippet = gu.page_snippet(ENTRANTS, [(RANDOMNESS, ["1"], [ENTRANTS[0]])])
        self.assertIn('base = ",".join(str(x) for x in sorted(entrants))', snippet)
        self.assertIn("pool = sorted(set(entrants) - set(removed))", snippet)


class BeaconPayloadTests(unittest.TestCase):
    SIG   = ("86f3a2c585656b9ae3b03fbe7a7711081105e002a7aa903cb7e6dad361e245ee"
             "91c907391a7e3deb3e0690d07adb8c91")
    RAND  = "d2143ecb66060474253def2fa507701c440166d31d06716a82aace2b3825bdf4"

    def test_randomness_is_sha256_of_signature_bytes(self):
        self.assertEqual(gu.randomness_from_signature(self.SIG), self.RAND)

    def test_derives_randomness_when_api_omits_it(self):
        payload = {"round": 30734566, "signature": self.SIG}
        beacon  = gu.beacon_from_payload(payload, 30734566)
        self.assertIsNotNone(beacon)
        self.assertEqual(beacon["randomness"], self.RAND)  # type: ignore[index]

    def test_accepts_matching_randomness(self):
        payload = {"round": 1, "signature": self.SIG, "randomness": self.RAND}
        self.assertEqual(gu.beacon_from_payload(payload, 1)["randomness"], self.RAND)  # type: ignore[index]

    def test_rejects_randomness_that_contradicts_signature(self):
        payload = {"round": 1, "signature": self.SIG, "randomness": "de" * 32}
        self.assertIsNone(gu.beacon_from_payload(payload, 1))

    def test_rejects_empty_and_malformed_payloads(self):
        self.assertIsNone(gu.beacon_from_payload({}, 1))
        self.assertIsNone(gu.beacon_from_payload({"round": 1}, 1))
        self.assertIsNone(gu.beacon_from_payload("nonsense", 1))
        self.assertIsNone(gu.beacon_from_payload({"round": 1, "signature": "zzzz"}, 1))

    def test_falls_back_to_round_number_when_absent(self):
        beacon = gu.beacon_from_payload({"signature": self.SIG}, 4242)
        self.assertEqual(beacon["round"], 4242)  # type: ignore[index]


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_returns_none_without_network(self):
        with patch.object(gu, "DRAND_MIRRORS", ("https://invalid.invalid",)):
            with patch.object(asyncio, "sleep", return_value=None):
                self.assertIsNone(await gu.fetch_drand_round(1, attempts=1, timeout=1))

    async def test_wait_skips_rounds_too_far_out(self):
        far = gu.round_for_timestamp(2**31)
        self.assertIsNone(await gu.wait_for_round(far, max_wait=5))

    async def test_wait_uses_fetch_for_past_round(self):
        beacon = {"round": 7, "randomness": RANDOMNESS, "signature": "sig"}

        async def fake_fetch(round_no, *args, **kwargs):
            return beacon

        with patch.object(gu, "fetch_drand_round", fake_fetch):
            self.assertEqual(await gu.wait_for_round(7), beacon)


if __name__ == "__main__":
    unittest.main()

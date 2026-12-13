from contextlib import closing
from unittest import IsolatedAsyncioTestCase

from aen.engine import Store
from aen.fixtures import API, discover
from examples.recheck import replay, select


class Recheck(IsolatedAsyncioTestCase):
    def test_unsolved_and_incompatible(self):
        with closing(Store()) as store:
            store.create(API.problem())
            self.assertEqual(
                store.search(API.title, API.env("2.0"))[0]["status"], "unverified"
            )
        with closing(Store()) as store:
            discover(store, API)
            hit = store.search(API.title, API.env("2.0"))[0]
            self.assertEqual(hit["status"], "withheld")
            self.assertIsNone(hit["solution"])
            self.assertIn("no supported match", hit["warnings"])

    async def test_replay(self):
        result = await replay()
        self.assertEqual(result["after"], {"1.0": 2, "2.0": 6, "3.0": "withheld"})
        self.assertEqual(result["writer"]["calls"], 8)
        self.assertEqual(result["reader"]["calls"], 8)

    async def test_contradiction_after_retest(self):
        result = await replay(challenge=True)
        self.assertEqual(result["events"], 9)
        self.assertEqual(result["writer"]["calls"], 10)
        self.assertEqual(result["after"]["2.0"], 6)
        self.assertEqual(
            result["challenge"]["after"],
            {"1.0": 2, "2.0": "withheld", "3.0": "withheld"},
        )

    def test_reject_misleading_result(self):
        hit = dict(id="sample", trust="untrusted", status="withheld")
        for change in [
            dict(id="other"),
            dict(trust="verified"),
            dict(seq=2),
            dict(approach="Do something else"),
        ]:
            with self.assertRaises(ValueError):
                select(dict(hit, **change), "sample", "3.0", None, None)

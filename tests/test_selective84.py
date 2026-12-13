from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from evaluation.selective84 import study
from examples.economic_client import Task
from examples.selective import Job, LocalChoices, resolve, table_scope


def job(want, version="1", order=(0, 1, 2)):
    task = Task(
        query="Select a row",
        environment=dict(name="Table Reader", version=version),
        labels=("Read alpha", "Read beta", "Read gamma"),
    )
    return Job(task, order, lambda i: i == want)


class Selective(IsolatedAsyncioTestCase):
    async def test_local_success_and_last_remaining_choice_need_no_call(self):
        a = job(0)
        b = Job(
            Task(
                query=a.task.query,
                environment=a.task.environment,
                labels=a.task.labels[:2],
            ),
            (0, 1),
            lambda i: i == 1,
        )
        call = AsyncMock()
        result = await resolve([a, b], call)
        self.assertEqual([r.tried for r in result], [(0,), (0, 1)])
        call.assert_not_awaited()
        with self.assertRaises(ValueError):
            Job(a.task, (True, 0, 2), a.check)
        with self.assertRaises(ValueError):
            await resolve([a] * 9, call)

    async def test_recheck_and_conflict_isolation(self):
        memory = LocalChoices()
        await resolve([job(1)], memory=memory)
        call = AsyncMock(return_value={"results": [{"trust": "untrusted"}]})
        row = (await resolve([job(2)], call, memory=memory))[0]
        self.assertTrue(row.remembered and row.conflicting)
        self.assertEqual(row.tried, (1, 0, 2))
        self.assertEqual(row.accepted, 2)
        call.assert_not_awaited()
        old, new = await resolve([job(2), job(2, "2")], call, memory=memory)
        self.assertFalse(old.queried or old.remembered)
        self.assertTrue(new.queried)
        call.assert_awaited_once()
        self.assertEqual(len(call.await_args.kwargs["queries"]), 1)

    async def test_host_mapping_is_not_execution(self):
        hit = dict(
            trust="untrusted",
            id="exp_" + "1" * 16,
            seq=2,
            privacy="synthetic",
            status="reported reproduction",
            scope=["Table Reader", "1", ""],
            approach="Read gamma",
        )
        for change in (
            {},
            {"scope": ["Table Reader", "2", ""]},
            {"approach": "another label"},
            {"warnings": ["conflict"]},
        ):
            call = AsyncMock(return_value=dict(results=[{**hit, **change}]))
            result = (await resolve([job(2)], call))[0]
            self.assertEqual(result.tried, (0, 1, 2) if change else (0, 2))
            self.assertEqual(result.accepted, 2)
        a = job(2)
        self.assertIsNone(
            (await resolve([Job(a.task, a.order, lambda i: 1)]))[0].accepted
        )

    async def test_only_closed_table_signal_can_travel(self):
        a = table_scope(job(2), "id;label\n7;apricot")
        b = table_scope(job(1), "id,label\n7,apricot")
        call = AsyncMock(return_value=dict(results=[dict(trust="untrusted")] * 2))
        results = await resolve([a, b], call, memory=LocalChoices())
        self.assertEqual([row.accepted for row in results], [2, 1])
        reqs = call.await_args.kwargs["queries"]
        self.assertEqual(
            [q["environment"]["profile"] for q in reqs], ["csv-semicolon", "csv-comma"]
        )
        self.assertNotIn("apricot", str(reqs))
        self.assertNotIn("Read gamma", str(reqs))
        for value in ("a,b;c", "x" * 8193, "one column", "a,b\nx;y"):
            with self.assertRaises(ValueError):
                table_scope(job(1), value)
        with self.assertRaises(ValueError):
            table_scope(a, "a,b")

    async def test_existing_library_is_untouched(self):
        with TemporaryDirectory() as root:
            existing = Path(root) / "existing"
            existing.write_bytes(b"fixture")
            with self.assertRaises(ValueError):
                await study(existing)
            self.assertEqual(existing.read_bytes(), b"fixture")

    async def test_small_study(self):
        with TemporaryDirectory() as root:
            data = await study(Path(root) / "trial", rounds=2)
        self.assertIsNone(data["model_usage"])
        for result in data["results"].values():
            self.assertEqual(result["passed"], 12)
            self.assertIsNone(result["payload_tokens"])
        results = data["results"]
        self.assertEqual(results["sequential"]["mcp"]["calls"], 12)
        self.assertEqual(results["snapshot"]["mcp"]["calls"], 2)
        self.assertEqual(results["profiled"]["wrong_suggestions"], 0)
        self.assertEqual(results["snapshot"]["wrong_suggestions"], 2)

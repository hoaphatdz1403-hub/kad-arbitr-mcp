"""Test the CLI's status-only loop without a browser, a model or a live server."""

import unittest
from unittest.mock import AsyncMock, patch

from tools.codex_check import follow_batch


RUN = "4a" * 16


def reply(status="reading", **markers):
    item = {
        "case_number": "А00-123/2020",
        "run_id": RUN,
        "empty_at_start": True,
        "archive_access_attempts": 0,
        "status": status,
        "complete": status == "completed",
    }
    return {"structuredContent": {**item, **markers}}


@patch("tools.codex_check.asyncio.sleep", new_callable=AsyncMock)
@patch("sys.stderr")
class FollowTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_the_same_run_to_completion(self, stderr, sleep):
        finished = reply("completed")
        request = AsyncMock(side_effect=[reply("recovering"), reply("checking"), finished])
        self.assertIs(await follow_batch(reply("searching"), request), finished)
        self.assertEqual([c.args for c in request.await_args_list], [(RUN,)] * 3)
        self.assertEqual(sleep.await_count, 3)

    async def test_no_more_requests_after_a_terminal_status(self, stderr, sleep):
        request = AsyncMock()
        for state in ("failed", "partial", "interrupted", "completed"):
            result = reply(state)
            self.assertIs(await follow_batch(result, request), result)
        error = {"isError": True}
        self.assertIs(await follow_batch(error, request), error)
        request.assert_not_awaited()

    async def test_reject_inconsistent_progress(self, stderr, sleep):
        for bad in (
            reply(run_id="bb" * 16), reply(case_number="А00-987/2020"),
            reply(empty_at_start=False), reply(archive_access_attempts=1),
            reply("completed", complete=False), reply("unknown"),
        ):
            request = AsyncMock(return_value=bad)
            with self.assertRaises(RuntimeError):
                await follow_batch(reply(), request)
            request.assert_awaited_once_with(RUN)

    async def test_wrong_run_at_entry(self, stderr, sleep):
        with self.assertRaises(RuntimeError):
            await follow_batch(reply(), AsyncMock(), "bb" * 16)

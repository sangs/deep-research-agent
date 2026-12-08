"""AI spend pause (decision D-26): the rules, and the ingest worker honouring them. No database, Gmail or LLM.

Run locally:  cd backend && uv run python -m unittest tests.test_ai_pause -v
"""

import asyncio
import pathlib
import sys
import unittest
from unittest import mock

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services import ai_pause, ingest  # noqa: E402

# Shared with tests/ai-pause.test.ts: both evaluate() implementations must agree.
CASES = [
    # (stored value, spent, expected reason)
    ({}, 0.0, None),
    ({}, 19.99, None),
    ({}, 20.0, 'limit'),
    ({'paused': True}, 0.0, 'owner'),
    ({'paused': True, 'override_month': '2026-12'}, 25.0, 'owner'),
    ({'override_month': '2026-12'}, 25.0, None),
    ({'override_month': '2026-11'}, 25.0, 'limit'),   # last month's override doesn't carry over
    ({'limit_usd': 30}, 25.0, None),
    ({'limit_usd': 0}, 20.0, 'limit'),                # invalid limit -> default $20
]


class EvaluateTests(unittest.TestCase):
    def test_rules(self):
        for value, spent, reason in CASES:
            with self.subTest(value=value, spent=spent):
                s = ai_pause.evaluate(value, spent, '2026-12')
                self.assertEqual(s['reason'], reason)
                self.assertEqual(s['paused'], reason is not None)

    def test_skipped_resets_each_month(self):
        v = {'skipped': {'month': '2026-11', 'count': 7, 'last_at': 1, 'last_what': 'x'}}
        self.assertEqual(ai_pause.evaluate(v, 0, '2026-12')['skipped']['count'], 0)
        v['skipped']['month'] = '2026-12'
        self.assertEqual(ai_pause.evaluate(v, 0, '2026-12')['skipped']['count'], 7)

    def test_fails_open_when_the_database_is_down(self):
        with mock.patch.object(ai_pause, 'state', mock.AsyncMock(side_effect=RuntimeError('db down'))):
            self.assertIsNone(asyncio.run(ai_pause.paused_reason()))


class WorkerPauseTests(unittest.TestCase):
    def run_worker(self, reason):
        finished, skips, summarized = [], [], []
        jobs = [{'id': 'job-1', 'mailbox_id': 'mb-1', 'message_ids': ['m1'], 'requested_by': 'u-1', 'timezone': 'UTC'}]

        async def claim():
            return jobs.pop() if jobs else None

        async def finish(job_id, status, error=None):
            finished.append((job_id, status, error))

        async def skip(what):
            skips.append(what)

        async def summarize(*a, **k):
            summarized.append(a[0])
            return 'done'

        class Conn:
            async def execute(self, *a): return None

        class Ctx:
            async def __aenter__(self): return Conn()
            async def __aexit__(self, *a): return False

        with mock.patch.object(ingest, 'worker_conn', lambda *a: Ctx()), \
             mock.patch.object(ingest, '_expire_stale', mock.AsyncMock()), \
             mock.patch.object(ingest, 'purge_audit_log', mock.AsyncMock()), \
             mock.patch.object(ingest, 'purge_deleted_accounts', mock.AsyncMock()), \
             mock.patch.object(ingest, '_claim_next', claim), \
             mock.patch.object(ingest, '_job_mailbox', mock.AsyncMock(return_value=mock.Mock(id='mb-1'))), \
             mock.patch.object(ingest, '_finish', finish), \
             mock.patch.object(ingest, '_summarize_ids', summarize), \
             mock.patch.object(ingest.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value=reason)), \
             mock.patch.object(ingest.ai_pause, 'record_skip', skip):
            asyncio.run(ingest.run_worker(sweep=False))
        return finished, skips, summarized

    def test_paused_job_is_marked_and_counted_not_run(self):
        finished, skips, summarized = self.run_worker('limit')
        self.assertEqual(summarized, [])
        self.assertEqual(finished, [('job-1', 'paused', ai_pause.PAUSED_MESSAGE['limit'])])
        self.assertEqual(skips, ['Newsletter background summary'])

    def test_running_job_is_unchanged(self):
        finished, skips, summarized = self.run_worker(None)
        self.assertEqual(summarized, ['job-1'])
        self.assertEqual(finished, [('job-1', 'done', None)])
        self.assertEqual(skips, [])

    def test_sweep_skips_and_counts_when_paused(self):
        skips = []

        async def skip(what):
            skips.append(what)

        with mock.patch.object(ingest, 'get_settings', mock.AsyncMock(return_value={'enabled': True})), \
             mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value='owner')), \
             mock.patch.object(ingest.ai_pause, 'record_skip', skip), \
             mock.patch.object(ingest.mailboxes, 'sweepable', mock.AsyncMock(side_effect=AssertionError('no sweep'))):
            asyncio.run(ingest._sweep_all(lambda m: None))
        self.assertEqual(skips, ['scheduled summarizing'])

    def test_a_job_stopped_by_the_pause_says_so(self):
        with mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value='owner')), \
             mock.patch.object(ingest.ai_pause, 'record_skip', mock.AsyncMock()):
            self.assertEqual(asyncio.run(ingest._capped_why('capped', 'daily budget reached')),
                             ('paused', ai_pause.PAUSED_MESSAGE['owner']))
        with mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value=None)):
            self.assertEqual(asyncio.run(ingest._capped_why('capped', 'daily budget reached')),
                             ('capped', 'daily budget reached'))
            self.assertEqual(asyncio.run(ingest._capped_why('done', 'x')), ('done', None))


if __name__ == '__main__':
    unittest.main()

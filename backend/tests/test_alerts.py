"""App-health alerts (decision D-28): what the two alert policies in scripts/alerts.sh rely on. No database, Gmail or LLM.

1. "Scheduled summarizing failing" counts failed job runs only, so every pause must end the job run normally.
2. "Gmail connection lost" matches the structured event mailboxes.mark_reauth writes, once per lost connection.

Run locally:  cd backend && uv run python -m unittest tests.test_alerts -v
"""

import asyncio
import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from jobs import ingest as job  # noqa: E402
from services import ingest, mailboxes  # noqa: E402


class _Conn:
    def __init__(self, fetchval=None):
        self.fetchval = mock.AsyncMock(return_value=fetchval)
        self.execute = mock.AsyncMock()


def _worker_conn(conn):
    @contextlib.asynccontextmanager
    async def cm(_reason):
        yield conn
    return cm


class PausedRunsEndNormally(unittest.TestCase):
    """A paused run must exit cleanly (Cloud Run: execution succeeded), or the job-failing alert would fire."""

    def _run_job(self, *, enabled: bool, paused: str | None):
        patches = [
            mock.patch.object(ingest, 'worker_conn', _worker_conn(_Conn())),
            mock.patch.object(ingest, '_expire_stale', mock.AsyncMock()),
            mock.patch.object(ingest, 'purge_audit_log', mock.AsyncMock()),
            mock.patch.object(ingest, 'purge_deleted_accounts', mock.AsyncMock()),
            mock.patch.object(ingest, '_claim_next', mock.AsyncMock(return_value=None)),
            mock.patch.object(ingest, 'get_settings', mock.AsyncMock(return_value={'enabled': enabled})),
            mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value=paused)),
            mock.patch.object(ingest.ai_pause, 'record_skip', mock.AsyncMock()),
            mock.patch.object(ingest.mailboxes, 'sweepable', mock.AsyncMock(side_effect=AssertionError('swept'))),
            mock.patch.object(job, 'push_costs', mock.AsyncMock()),
            mock.patch.object(job, 'close_pool', mock.AsyncMock()),
            mock.patch.object(sys, 'argv', ['jobs.ingest']),
        ]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            asyncio.run(job.main())  # raises -> the run would count as failed
            return job.push_costs

    def test_owner_switched_scheduled_summarizing_off(self):
        push = self._run_job(enabled=False, paused=None)
        push.assert_awaited_once()  # housekeeping still runs

    def test_ai_spend_paused_by_owner(self):
        self._run_job(enabled=True, paused='owner').assert_awaited_once()

    def test_ai_spend_paused_at_the_monthly_limit(self):
        self._run_job(enabled=True, paused='limit').assert_awaited_once()

    def test_one_mailbox_failing_does_not_fail_the_run(self):
        box = mock.Mock(id='mb-1')
        with mock.patch.object(ingest, 'get_settings', mock.AsyncMock(return_value={'enabled': True})), \
             mock.patch.object(ingest.ai_pause, 'paused_reason', mock.AsyncMock(return_value=None)), \
             mock.patch.object(ingest, 'worker_conn', _worker_conn(_Conn())), \
             mock.patch.object(ingest.mailboxes, 'sweepable', mock.AsyncMock(return_value=[box])), \
             mock.patch.object(ingest, 'app_spent_today', mock.AsyncMock(return_value=0.0)), \
             mock.patch.object(ingest, '_sweep_mailbox', mock.AsyncMock(side_effect=RuntimeError('Gmail said no'))), \
             mock.patch.object(ingest, '_record_failed_sweep', mock.AsyncMock()) as failed, \
             mock.patch.object(ingest.mailboxes, 'record_sweep', mock.AsyncMock()), \
             mock.patch.object(ingest.newsletter_store, 'purge_expired', mock.AsyncMock()):
            asyncio.run(ingest._sweep_all(lambda m: None))
        failed.assert_awaited_once()


class ReauthEvent(unittest.TestCase):
    def _mark(self, changed):
        out = io.StringIO()
        with mock.patch.object(mailboxes, 'worker_conn', _worker_conn(_Conn(fetchval=changed))), \
             contextlib.redirect_stdout(out):
            asyncio.run(mailboxes.mark_reauth('mb-1', 'Google refused the stored access (revoked or expired)'))
        return out.getvalue()

    def test_event_matches_the_alert_filter(self):
        line = json.loads(self._mark('mb-1'))
        # scripts/alerts.sh filters on exactly this; renaming it silently breaks the alert.
        self.assertEqual(line['event'], 'mailbox_reauth_required')
        self.assertIn('event = "mailbox_reauth_required"', (BACKEND / 'scripts/alerts.sh').read_text().replace('\\"', '"'))
        self.assertEqual(line['severity'], 'WARNING')
        self.assertEqual(line['mailbox_id'], 'mb-1')

    def test_no_email_address_in_the_event(self):
        self.assertNotIn('@', self._mark('mb-1'))

    def test_already_marked_mailbox_writes_no_second_event(self):
        self.assertEqual(self._mark(None), '')


if __name__ == '__main__':
    unittest.main()

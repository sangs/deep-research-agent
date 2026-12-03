"""Newsletter catch-up (decision D-20): ask first, newest-only, outside-sender cap, Stop and the
budget stop for one-off jobs, and "unchanged when not asked". No database, Gmail or LLM.

Run locally:  cd backend && uv run python -m unittest tests.test_catchup -v
"""

import asyncio
import pathlib
import sys
import unittest
from unittest import mock

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services import gmail_service, ingest  # noqa: E402

LIMIT = ingest.INLINE_SUMMARY_LIMIT


def email(i: str) -> dict:
    return {'id': i, 'subject': f'Subject {i}', 'from': 'News <n@x.com>', 'date': '', 'body': 'b',
            'snippet': f'preview {i}', 'links': []}


class DigestCatchupTests(unittest.TestCase):
    def run_digest(self, n_new, catchup=None, phrase=None, senders=None):
        ids = [f'm{i:03d}' for i in range(n_new)]
        events = []

        async def emit(e):
            events.append(e)

        summarized = []

        async def summarize(fetched, *a, **k):
            summarized.extend(e['id'] for e in fetched)
            return {i: f'summary of {e["id"]}' for i, e in enumerate(fetched)}

        fields = {f: None for f in gmail_service.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        mb = gmail_service.Mailbox(**fields)
        request_job = mock.AsyncMock(return_value={'id': 'job-1', 'status': 'queued', 'total': n_new, 'done_count': 0})
        kwargs = {} if catchup is None else {'catchup': catchup}
        with mock.patch.object(gmail_service.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(gmail_service, 'load_sources', mock.AsyncMock(return_value={'newsletters': ['list.example']})), \
             mock.patch.object(gmail_service, 'list_message_ids', lambda s, q, max_results=500: (ids, False)), \
             mock.patch.object(gmail_service.newsletter_store, 'load_emails', mock.AsyncMock(return_value={})), \
             mock.patch.object(gmail_service.newsletter_store, 'save_emails', mock.AsyncMock()), \
             mock.patch.object(gmail_service.newsletter_store, 'purge_expired', mock.AsyncMock()), \
             mock.patch.object(gmail_service, 'fetch_emails_by_id', lambda s, xs: [email(x) for x in xs]), \
             mock.patch.object(gmail_service, 'fetch_metadata_by_id', lambda s, xs: [
                 {k: v for k, v in email(x).items() if k not in ('links', 'body')} for x in xs]), \
             mock.patch.object(gmail_service, '_summarize_via_openrouter', summarize), \
             mock.patch.object(gmail_service, 'ensure_label', lambda *a: 'L'), \
             mock.patch.object(gmail_service, 'add_label', lambda *a: None), \
             mock.patch.object(gmail_service.ingest, 'request_job', request_job), \
             mock.patch.object(gmail_service.ingest, 'cost_per_summary', mock.AsyncMock(return_value=0.01)), \
             mock.patch.object(gmail_service, 'suggest_sender', mock.AsyncMock(return_value=None)):
            digest = asyncio.run(gmail_service.run_gmail_digest(
                'week', senders, phrase, True, emit, mailbox=mb, requested_by='u-1',
                understand_from=True, **kwargs))
        return digest, events, summarized, request_job

    def articles(self, digest):
        return [a for t in digest.topics for a in t.articles]

    def test_without_ask_a_large_run_starts_the_job_as_before(self):
        digest, events, summarized, job = self.run_digest(LIMIT + 5)
        self.assertIsNone(digest)
        job.assert_awaited_once()
        self.assertEqual([e['type'] for e in events if e['type'] == 'ingest'], ['ingest'])
        self.assertEqual(summarized, [])

    def test_ask_stops_before_any_spend_and_reports_the_estimate(self):
        digest, events, summarized, job = self.run_digest(LIMIT + 5, catchup='ask')
        self.assertIsNone(digest)
        job.assert_not_awaited()
        self.assertEqual(summarized, [])
        ask = [e for e in events if e['type'] == 'catchup_required'][0]
        self.assertEqual(ask, {'type': 'catchup_required', 'new_count': LIMIT + 5, 'stored_count': 0,
                               'estimate_usd': round((LIMIT + 5) * 0.01, 2), 'inline_limit': LIMIT})

    def test_newest_summarizes_the_newest_limit_and_shows_the_rest_with_previews(self):
        digest, _, summarized, job = self.run_digest(LIMIT + 5, catchup='newest')
        job.assert_not_awaited()
        self.assertEqual(summarized, [f'm{i:03d}' for i in range(LIMIT)])  # newest first from Gmail
        arts = self.articles(digest)
        self.assertEqual(len(arts), LIMIT + 5)  # nothing hidden
        previews = [a for a in arts if a.excerpt.startswith('preview')]
        self.assertEqual(len(previews), 5)
        self.assertTrue(any('Only the newest' in n for n in digest.notices))

    def test_background_choice_starts_the_job(self):
        digest, _, _, job = self.run_digest(LIMIT + 5, catchup='background')
        self.assertIsNone(digest)
        job.assert_awaited_once()

    def test_outside_senders_never_start_a_job_nor_ask(self):
        for kwargs in ({'phrase': 'from some new sender'}, {'senders': ['someone@new.example']}):
            digest, events, summarized, job = self.run_digest(LIMIT + 5, catchup='ask', **kwargs)
            job.assert_not_awaited()
            self.assertFalse(any(e['type'] == 'catchup_required' for e in events))
            self.assertEqual(len(summarized), LIMIT)
            self.assertEqual(len(self.articles(digest)), LIMIT + 5)
            self.assertTrue(any('outside your list' in n for n in digest.notices))

    def test_small_runs_are_unchanged_even_with_ask(self):
        digest, events, summarized, job = self.run_digest(LIMIT, catchup='ask')
        job.assert_not_awaited()
        self.assertEqual(len(summarized), LIMIT)
        self.assertFalse(any(e['type'] == 'catchup_required' for e in events))
        self.assertEqual(digest.notices, [])


class WorkerTests(unittest.TestCase):
    def run_ids(self, cancelled_after=None, cap_after=None, n=45):
        calls = {'chunks': 0}

        async def is_cancelled(job_id):
            return cancelled_after is not None and calls['chunks'] >= cancelled_after

        async def cap():
            return cap_after is not None and calls['chunks'] >= cap_after

        async def summarize(emails, *a, **k):
            calls['chunks'] += 1
            return {i: 's' for i in range(len(emails))}

        fields = {f: None for f in ingest.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        with mock.patch.object(ingest, '_is_cancelled', is_cancelled), \
             mock.patch.object(ingest, '_progress', mock.AsyncMock()), \
             mock.patch.object(ingest, '_record_usage', mock.AsyncMock()), \
             mock.patch.object(ingest.newsletter_store, 'load_emails', mock.AsyncMock(return_value={})), \
             mock.patch.object(ingest.newsletter_store, 'save_emails', mock.AsyncMock()), \
             mock.patch('services.gmail_service.fetch_emails_by_id', lambda s, xs: [email(x) for x in xs]), \
             mock.patch('services.gmail_service._summarize_via_openrouter', summarize):
            status = asyncio.run(ingest._summarize_ids(
                'job-1', ingest.Mailbox(**fields), [f'm{i}' for i in range(n)], object(), 'u-1', '2026-12-03', cap))
        return status, calls['chunks']

    def test_runs_to_done(self):
        self.assertEqual(self.run_ids(), ('done', 3))

    def test_stop_ends_between_chunks(self):
        self.assertEqual(self.run_ids(cancelled_after=1), ('cancelled', 1))

    def test_budget_stop_ends_between_chunks(self):
        self.assertEqual(self.run_ids(cap_after=2), ('capped', 2))


class LimitTests(unittest.TestCase):
    def test_daily_limit_is_the_default_or_a_larger_raise(self):
        class Conn:
            def __init__(self, v): self.v = v
            async def fetchval(self, *a): return self.v

        class Ctx:
            def __init__(self, v): self.v = v
            async def __aenter__(self): return Conn(self.v)
            async def __aexit__(self, *a): return False

        for raised, expected in ((None, ingest.USER_DAILY_BUDGET_USD), (4.0, 4.0), (1.0, ingest.USER_DAILY_BUDGET_USD)):
            with mock.patch.object(ingest, 'user_conn', lambda uid, v=raised: Ctx(v)):
                self.assertEqual(asyncio.run(ingest._daily_limit('u-1', '2026-12-03')), expected)


if __name__ == '__main__':
    unittest.main()

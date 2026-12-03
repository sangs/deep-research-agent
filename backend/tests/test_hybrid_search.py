"""Newsletter hybrid subject search (design 18): switch, fallback, tier tagging and the
"toggle off = today's behaviour" guarantee. No database, Gmail or Vertex calls.

Run locally:  cd backend && uv run python -m unittest tests.test_hybrid_search -v
"""

import asyncio
import os
import pathlib
import sys
import unittest
from unittest import mock

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services import gmail_service, newsletter_index  # noqa: E402
from services.embeddings import vector_literal  # noqa: E402
from services.mailboxes import Mailbox  # noqa: E402


def mailbox() -> Mailbox:
    fields = {f: None for f in Mailbox.__dataclass_fields__}
    fields.update(id='mb-1', user_id='user-1')
    return Mailbox(**fields)


class SwitchTests(unittest.TestCase):
    """Kill switch (env) AND the owner's choice on /admin (decision D-17)."""

    def check(self, role, stored, env):
        from services import feature_access
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(feature_access, '_stored', mock.AsyncMock(return_value=stored)):
            for k in ('NEWSLETTER_HYBRID_ENABLED', 'NEWSLETTER_HYBRID_SCOPE'):
                if k not in env:
                    os.environ.pop(k, None)
            return asyncio.run(newsletter_index.hybrid_enabled(role))

    def test_kill_switch_overrides_the_page(self):
        self.assertFalse(self.check('owner', {'newsletter_hybrid': 'all'}, {}))
        self.assertFalse(self.check('owner', {'newsletter_hybrid': 'all'}, {'NEWSLETTER_HYBRID_ENABLED': 'false'}))

    def test_owner_choice_decides_who(self):
        on = {'NEWSLETTER_HYBRID_ENABLED': 'true'}
        self.assertTrue(self.check('owner', {'newsletter_hybrid': 'owner'}, on))
        self.assertFalse(self.check('member', {'newsletter_hybrid': 'owner'}, on))
        self.assertTrue(self.check('member', {'newsletter_hybrid': 'all'}, on))
        self.assertFalse(self.check('owner', {'newsletter_hybrid': 'off'}, on))

    def test_no_stored_choice_falls_back_to_the_legacy_env_scope(self):
        on = {'NEWSLETTER_HYBRID_ENABLED': 'true'}
        self.assertTrue(self.check('owner', {}, on))
        self.assertFalse(self.check('member', {}, on))
        self.assertTrue(self.check('member', {}, {**on, 'NEWSLETTER_HYBRID_SCOPE': 'all'}))
        self.assertFalse(self.check('member', {'newsletter_hybrid': 'bogus'}, on))  # invalid → default


class QueryTests(unittest.TestCase):
    def test_word_only_query_is_unchanged(self):
        # Toggle off must be exactly today's Gmail match (design 18 D8).
        q = gmail_service.build_query('2026-11-01T00:00:00+00:00', '2026-11-02T00:00:00+00:00', ['a@x.com'], 'agent')
        self.assertEqual(q, 'after:1793491200 before:1793577600 (from:a@x.com) subject:(agent)')  # 2026-11-01/02 UTC

    def test_vector_literal(self):
        self.assertEqual(vector_literal([0.5, -1.0, 1e-9]), '[0.5,-1,1e-09]')


class FakeService:
    """Gmail stand-in: list() returns ids by whether the query has a subject filter."""

    def __init__(self, all_ids, exact_ids):
        self.all_ids, self.exact_ids = all_ids, exact_ids


def fake_list(service, query, max_results=500):
    ids = service.exact_ids if 'subject:(' in query else service.all_ids
    return ids[:max_results], False


class HybridSelectTests(unittest.TestCase):
    def run_select(self, **patches):
        svc = FakeService(['m1', 'm2', 'm3', 'm4'], ['m2'])
        base = {
            'list_message_ids': fake_list,
            'embed_query': mock.AsyncMock(return_value=[0.1] * 768),
        }
        base.update(patches)
        idx = {
            'missing_ids': mock.AsyncMock(return_value=[]),
            'index_emails': mock.AsyncMock(return_value=0),
            'correct_phrase': mock.AsyncMock(return_value=None),
            'hybrid_tiers': mock.AsyncMock(return_value=newsletter_index.Tiers(
                exact=['m2', 'm3'], related=['m4'], scores={'m2': 0.7, 'm3': 0.6, 'm4': 0.66}, band_size=1)),
        }
        idx.update({k: v for k, v in patches.items() if k in idx})
        with mock.patch.multiple(gmail_service, **{k: v for k, v in base.items() if k not in idx}), \
             mock.patch.multiple(gmail_service.newsletter_index, **idx), \
             mock.patch.object(gmail_service.newsletter_store, 'load_emails', mock.AsyncMock(return_value={})):
            return asyncio.run(gmail_service._hybrid_select(svc, mailbox(), '2026-11-01', '2026-11-02', ['a@x.com'], 'agent')), idx

    def test_groups_exact_first_then_related(self):
        (ids, truncated, tiers, notices), _ = self.run_select()
        self.assertEqual(ids, ['m2', 'm3', 'm4'])
        self.assertFalse(truncated)
        self.assertEqual(tiers.related, ['m4'])
        self.assertEqual(notices, [])

    def test_meaning_failure_falls_back_to_exactly_gmails_word_match(self):
        (ids, _, tiers, notices), _ = self.run_select(index_emails=mock.AsyncMock(side_effect=RuntimeError('vertex down')))
        self.assertEqual(ids, ['m2'])  # Gmail's subject:(…) list only
        self.assertIsNone(tiers)
        self.assertEqual(notices, [gmail_service.HYBRID_UNAVAILABLE_NOTICE])

    def test_a_corrected_typo_is_searched_and_named(self):
        tiers = newsletter_index.Tiers(exact=['m1'], related=[], scores={}, corrected_phrase='security')
        embed = mock.AsyncMock(return_value=[0.2] * 768)
        (ids, _, _, notices), idx = self.run_select(
            correct_phrase=mock.AsyncMock(return_value='security'),
            hybrid_tiers=mock.AsyncMock(return_value=tiers),
            embed_query=embed,
        )
        self.assertEqual(ids, ['m1'])
        self.assertEqual(notices, [])  # a note, not a warning: run_gmail_digest adds it to search_notes
        self.assertEqual(embed.await_args_list[-1].args[0], 'security')  # the corrected phrase is what's embedded
        self.assertEqual(idx['hybrid_tiers'].await_args.args[4], 'security')

    def test_gmail_client_is_never_used_from_two_threads_at_once(self):
        # httplib2 isn't thread-safe; overlapping calls broke TLS in production (2026-12-03).
        import threading, time
        state = {'active': 0, 'max': 0, 'threads': set()}
        lock = threading.Lock()

        def slow_list(service, query, max_results=500):
            with lock:
                state['active'] += 1
                state['max'] = max(state['max'], state['active'])
                state['threads'].add(threading.get_ident())
            time.sleep(0.05)
            with lock:
                state['active'] -= 1
            return fake_list(service, query, max_results)

        (ids, _, _, _), _ = self.run_select(list_message_ids=slow_list)
        self.assertEqual(ids, ['m2', 'm3', 'm4'])
        self.assertEqual(state['max'], 1)

    def test_nothing_is_summarized_to_index(self):
        # Design 18 D1: indexing uses stored summaries or Gmail metadata only.
        src = (BACKEND / 'services' / 'newsletter_index.py').read_text()
        self.assertNotIn('_summarize_via_openrouter', src)
        self.assertNotIn('chat_completion', src)


class DigestTaggingTests(unittest.TestCase):
    def test_articles_carry_their_group_and_score(self):
        emails = [
            {'id': 'm2', 'subject': 'AI agents', 'from': 'A <a@x.com>', 'date': '', 'snippet': 's', 'links': [], 'summary': 'x'},
            {'id': 'm4', 'subject': 'Durable execution', 'from': 'B <b@x.com>', 'date': '', 'snippet': 's', 'links': [], 'summary': 'y'},
        ]
        digest = gmail_service._build_newsletter_digest(emails, [[0, 1]], ['Agents'], {0: 'x', 1: 'y'}, 'week')
        self.assertEqual(digest.search_version, 1)  # default: word match only
        self.assertTrue(all(a.match_tier is None for t in digest.topics for a in t.articles))


if __name__ == '__main__':
    unittest.main()


class BelowCutoffTests(unittest.TestCase):
    """Decision D-23: the 2.0 ≤ z < 2.5 band, listed for the owner only."""

    def rows(self):
        def row(i, z, exact=False):
            return {'message_id': f'm{i}', 'subject': f'Subject {i}', 'sender': f'S{i} <s{i}@x.com>',
                    'email_date': 1764460800000, 'exact': exact, 'meaning': 0.5 + z / 10, 'z': z, 'n': 40}
        return ([row(0, 0.1, exact=True), row(1, 3.0), row(2, 2.2), row(3, 2.45), row(4, 1.9)]
                + [row(i, 0.0) for i in range(5, 40)])

    def test_tiers_return_the_band_highest_first(self):
        rows = self.rows()

        class Conn:
            async def fetch(self, *a):
                return rows

        class Ctx:
            async def __aenter__(self):
                return Conn()

            async def __aexit__(self, *a):
                return False

        with mock.patch.object(newsletter_index, 'user_conn', lambda uid: Ctx()):
            tiers = asyncio.run(newsletter_index.hybrid_tiers(
                mailbox(), [r['message_id'] for r in rows], [], 'agents', None, [0.1] * 768))
        self.assertEqual(tiers.related, ['m1'])
        self.assertEqual(tiers.band_size, 2)
        self.assertEqual([b['message_id'] for b in tiers.band], ['m3', 'm2'])
        self.assertEqual(tiers.band[0]['subject'], 'Subject 3')

    def test_items_carry_subject_sender_date_and_scores(self):
        tiers = newsletter_index.Tiers(band=[{'message_id': 'm3', 'subject': 'S', 'sender': 'A <a@x.com>',
                                              'email_date': 1764460800000, 'meaning': 0.7449, 'z': 2.4467}])
        [item] = gmail_service._below_cutoff_items(tiers, 'America/Los_Angeles')
        self.assertEqual((item.date, item.meaning, item.z), ('2025-11-29', 0.745, 2.45))

    def run_digest(self, show):
        tiers = newsletter_index.Tiers(band=[{'message_id': 'm3', 'subject': 'S', 'sender': 'A', 'email_date': None,
                                              'meaning': 0.7, 'z': 2.3}], band_size=1)
        fields = {f: None for f in gmail_service.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        with mock.patch.object(gmail_service.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(gmail_service, 'load_sources', mock.AsyncMock(return_value={'newsletters': ['l.example']})), \
             mock.patch.object(gmail_service, '_hybrid_select', mock.AsyncMock(return_value=([], False, tiers, []))):
            return asyncio.run(gmail_service.run_gmail_digest(
                'week', None, 'agents', False, None, mailbox=gmail_service.Mailbox(**fields), hybrid=True,
                understand_from=True, show_below_cutoff=show))

    def test_only_when_asked_for(self):
        self.assertEqual([b.message_id for b in self.run_digest(True).below_cutoff], ['m3'])
        self.assertEqual(self.run_digest(False).below_cutoff, [])

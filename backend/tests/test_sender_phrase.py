"""'from <sender> about <topic>' in the Newsletter phrase (decision D-19). No database or Gmail.

Run locally:  cd backend && uv run python -m unittest tests.test_sender_phrase -v
"""

import asyncio
import pathlib
import sys
import unittest
from unittest import mock

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from services import gmail_service  # noqa: E402
from services.sender_phrase import SenderPhrase, best_stored_match, clean_topic, parse_sender_phrase  # noqa: E402


class ParseTests(unittest.TestCase):
    def p(self, phrase):
        return parse_sender_phrase(phrase)

    def test_sender_only_and_with_topic(self):
        self.assertEqual(self.p('emails from mercer county library'),
                         SenderPhrase('mercer county library', '(mercer county library)', ''))
        self.assertEqual(self.p('From Mercer County Library about book sales'),
                         SenderPhrase('mercer county library', '(mercer county library)', 'book sales'))
        self.assertEqual(self.p('newsletters from the deep view regarding agents').gmail_term, '(deep view)')

    def test_a_topic_that_merely_contains_from_is_not_a_sender(self):
        for phrase in ('lessons from failed startups', 'agent frameworks', 'AI news from Europe', ''):
            self.assertIsNone(self.p(phrase), phrase)

    def test_on_does_not_split_names(self):
        self.assertEqual(self.p('from letters on tech').label, 'letters on tech')

    def test_addresses_domains_and_spoken_forms(self):
        self.assertEqual(self.p('from news@mcl.org about events').gmail_term, 'news@mcl.org')
        self.assertEqual(self.p('from libraryaware.com').gmail_term, 'libraryaware.com')
        self.assertEqual(self.p('from news at mcl dot org').gmail_term, 'news@mcl.org')
        self.assertEqual(self.p('emails from mcl dot org').gmail_term, 'mcl.org')

    def test_generic_trailing_words_and_possessives_are_dropped(self):
        self.assertEqual(self.p('from TLDR newsletter').gmail_term, '(tldr)')
        self.assertEqual(self.p("from Linas's newsletter").gmail_term, '(linas)')

    def test_nothing_can_change_the_gmail_query(self):
        t = self.p('from evil) OR subject:(x -foo "bar" {baz}').gmail_term
        self.assertNotRegex(t[1:-1], r'[()"{}:]')
        self.assertNotRegex(t, r'(^|\s)[-+]')
        self.assertIsNone(self.p('from ()'))


class CleanTopicTests(unittest.TestCase):
    """Decision D-21: filler around a spoken or typed topic."""

    def test_filler_is_dropped(self):
        for phrase, topic in (('All AI emails', 'AI'), ('about AI', 'AI'), ('AI emails', 'AI'),
                              ('emails about AI', 'AI'), ('AI newsletters', 'AI'), ('regarding agents', 'agents'),
                              ('all the AI news emails', 'AI news'), ('all emails', ''), ('newsletters', '')):
            self.assertEqual(clean_topic(phrase), topic, phrase)

    def test_real_topics_are_unchanged(self):
        for phrase in ('agent frameworks', 'email marketing', 'newsletter design tips', 'AI', 'lessons from failed startups'):
            self.assertEqual(clean_topic(phrase), phrase)

    def test_sender_topic_is_cleaned_too(self):
        self.assertEqual(parse_sender_phrase('from tldr about all AI emails').topic, 'AI')


class SuggestTests(unittest.TestCase):
    STORED = [
        'Daily Dose of DS <avi@dailydoseofds.com>',
        'Compounding Quality  <qualitycompounding@substack.com>',
        'Meng Li from AI Disruption <aidisruption@substack.com>',
        'noreply@example.com',
    ]

    def test_close_names_are_suggested(self):
        self.assertEqual(best_stored_match('daily dose of data science', self.STORED),
                         {'name': 'Daily Dose of DS', 'address': 'avi@dailydoseofds.com'})
        self.assertEqual(best_stored_match('compunding quality', self.STORED)['address'], 'qualitycompounding@substack.com')

    def test_unrelated_names_are_not(self):
        self.assertIsNone(best_stored_match('mercer county library', self.STORED))


class PipelineTests(unittest.TestCase):
    """The sender replaces the senders list; the rest is the topic; 'From addresses' wins."""

    def run_digest(self, phrase, senders=None, understand_from=True, listed=()):
        queries = []

        def fake_list(service, query, max_results=500):
            queries.append(query)
            return list(listed), False

        fields = {f: None for f in gmail_service.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        mb = gmail_service.Mailbox(**fields)
        suggest = mock.AsyncMock(return_value={'name': 'Daily Dose of DS', 'address': 'avi@dailydoseofds.com'})
        with mock.patch.object(gmail_service.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(gmail_service, 'load_sources', mock.AsyncMock(return_value={'newsletters': ['list.example']})), \
             mock.patch.object(gmail_service, 'list_message_ids', fake_list), \
             mock.patch.object(gmail_service, 'suggest_sender', suggest):
            digest = asyncio.run(gmail_service.run_gmail_digest(
                'week', senders, phrase, False, None, mailbox=mb, understand_from=understand_from))
        return queries, digest, suggest

    def test_named_sender_replaces_the_list_and_topic_is_the_rest(self):
        queries, digest, _ = self.run_digest('emails from daily dose of data science about agents')
        self.assertIn('(from:(daily dose of data science))', queries[0])
        self.assertIn('subject:(agents)', queries[0])
        self.assertNotIn('list.example', queries[0])
        self.assertEqual((digest.search_sender, digest.search_topic), ('daily dose of data science', 'agents'))
        self.assertEqual(digest.sender_suggestion['name'], 'Daily Dose of DS')  # nothing matched → suggestion

    def test_from_addresses_box_wins_and_mcp_is_unchanged(self):
        queries, digest, suggest = self.run_digest('from mercer county library', senders=['a@x.com'])
        self.assertIn('(from:a@x.com)', queries[0])
        self.assertIn('subject:(from mercer county library)', queries[0])
        self.assertIsNone(digest.search_sender)
        suggest.assert_not_called()
        queries, _, _ = self.run_digest('from mercer county library', understand_from=False)
        self.assertIn('(from:list.example)', queries[0])

    def test_filler_is_dropped_and_said(self):
        queries, digest, _ = self.run_digest('All AI emails')
        self.assertIn('subject:(AI)', queries[0])
        self.assertEqual((digest.search_notes, digest.notices), (['Searching for: AI'], []))
        queries, digest, _ = self.run_digest('all emails')
        self.assertNotIn('subject:', queries[0])
        self.assertEqual(digest.search_notes, ['Searching for: all emails (no topic words left)'])

    def test_plain_topics_get_no_notice_and_mcp_is_unchanged(self):
        _, digest, _ = self.run_digest('agent frameworks')
        self.assertEqual((digest.search_notes, digest.notices), ([], []))
        queries, digest, _ = self.run_digest('All AI emails', understand_from=False)
        self.assertIn('subject:(All AI emails)', queries[0])
        self.assertEqual(digest.search_notes, [])

    def test_ordinary_topics_use_the_senders_list(self):
        queries, digest, _ = self.run_digest('lessons from failed startups')
        self.assertIn('(from:list.example)', queries[0])
        self.assertIsNone(digest.search_sender)


if __name__ == '__main__':
    unittest.main()


class MostWordsTests(unittest.TestCase):
    """Decision D-24: no subject has every word → the subjects with the most of them."""

    SUBJECTS = {'m1': 'AI agents weekly', 'm2': 'The AI brief', 'm3': 'Market news', 'm4': 'Cooking tips'}

    def fake_list(self, service, query, max_results=500):
        self.queries.append(query)
        word = query.rsplit('subject:(', 1)[1].rstrip(')').lower() if 'subject:(' in query else None
        ids = [i for i, s in self.SUBJECTS.items() if word is None or word in s.lower().split()]
        return ids, False

    def setUp(self):
        self.queries = []

    def most(self, phrase):
        with mock.patch.object(gmail_service, 'list_message_ids', self.fake_list):
            return gmail_service.most_words_match(object(), 'after:1 before:2 (from:x.com)', phrase)

    def test_the_words_that_match_most(self):
        self.assertEqual(self.most('AI news'), (['m1', 'm2', 'm3'], ['AI', 'news']))
        self.assertEqual(self.most('AI agents news'), (['m1'], ['AI', 'agents']))

    def test_one_word_or_no_match_gives_nothing(self):
        self.assertEqual(self.most('AI'), ([], []))
        self.assertEqual(self.most('zebra quantum'), ([], []))

    def test_operators_cannot_get_in(self):
        self.most('-news +AI (x')
        self.assertTrue(all(q.endswith(('subject:(news)', 'subject:(AI)', 'subject:(x)')) for q in self.queries), self.queries)

    def run_digest(self, phrase, gmail_subjects_have_all=False):
        queries = []

        def fake_list(service, query, max_results=500):
            queries.append(query)
            if 'subject:(AI news)' in query:
                return (['m9'] if gmail_subjects_have_all else []), False
            return (['m1', 'm2'] if 'subject:(AI)' in query else []), False

        fields = {f: None for f in gmail_service.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        with mock.patch.object(gmail_service.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(gmail_service, 'load_sources', mock.AsyncMock(return_value={'newsletters': ['l.example']})), \
             mock.patch.object(gmail_service, 'list_message_ids', fake_list), \
             mock.patch.object(gmail_service.newsletter_store, 'load_emails', mock.AsyncMock(
                 return_value={i: {'id': i, 'subject': 'AI', 'from': 'x', 'date': '', 'summary': 's', 'links': []} for i in ('m1', 'm2', 'm9')})), \
             mock.patch.object(gmail_service.newsletter_store, 'save_emails', mock.AsyncMock()), \
             mock.patch.object(gmail_service.newsletter_store, 'purge_expired', mock.AsyncMock()), \
             mock.patch.object(gmail_service, '_cluster_via_llm_batched', mock.AsyncMock(return_value=([[0, 1]] if not gmail_subjects_have_all else [[0]], ['AI']))), \
             mock.patch.object(gmail_service, 'ensure_label', lambda *a: 'L'), \
             mock.patch.object(gmail_service, 'add_label', lambda *a: None):
            return asyncio.run(gmail_service.run_gmail_digest(
                'week', None, phrase, False, None, mailbox=gmail_service.Mailbox(**fields), understand_from=True))

    def test_digest_falls_back_and_says_so(self):
        digest = self.run_digest('AI news')
        self.assertEqual(digest.search_notes, ['No subject has all of “AI news”; showing subjects with “AI”.'])
        self.assertEqual(sum(len(t.articles) for t in digest.topics), 2)

    def test_full_match_is_unchanged(self):
        digest = self.run_digest('AI news', gmail_subjects_have_all=True)
        self.assertEqual(digest.search_notes, [])


class SenderHintTests(unittest.TestCase):
    """Decision D-25: a name said without "from" finds no subjects → count that sender, offer "from <name>"."""

    def run_digest(self, phrase, senders=None, vanguard_mail=5, related=None):
        queries = []
        hybrid = related is not None

        async def no_new_summaries(fetched, *a, **k):
            assert not fetched, 'no email should need a new summary'
            return {}

        def fake_list(service, query, max_results=500):
            queries.append((query, max_results))
            if 'from:(vanguard)' in query and 'subject:' not in query:
                return [f'v{i}' for i in range(vanguard_mail)], False
            return [], False

        fields = {f: None for f in gmail_service.Mailbox.__dataclass_fields__}
        fields.update(id='mb-1', user_id='u-1')
        with mock.patch.object(gmail_service.mailboxes, 'gmail_service', mock.AsyncMock(return_value=object())), \
             mock.patch.object(gmail_service, 'load_sources', mock.AsyncMock(return_value={'newsletters': ['l.example']})), \
             mock.patch.object(gmail_service, 'list_message_ids', fake_list), \
             mock.patch.object(gmail_service.newsletter_store, 'load_emails', mock.AsyncMock(return_value={})), \
             mock.patch.object(gmail_service.newsletter_store, 'save_emails', mock.AsyncMock()), \
             mock.patch.object(gmail_service.newsletter_store, 'purge_expired', mock.AsyncMock()), \
             mock.patch.object(gmail_service, 'suggest_sender', mock.AsyncMock(return_value=None)), \
             mock.patch.object(gmail_service, '_hybrid_select', mock.AsyncMock(return_value=(
                 list(related or []), False, gmail_service.newsletter_index.Tiers(related=list(related or [])), []))), \
             mock.patch.object(gmail_service.newsletter_store, 'load_emails', mock.AsyncMock(return_value={
                 i: {'id': i, 'subject': 'VC weekly', 'from': 'x', 'date': '', 'summary': 's', 'links': []} for i in (related or [])})), \
             mock.patch.object(gmail_service, '_cluster_via_llm_batched', mock.AsyncMock(return_value=([[0]], ['VC']))), \
             mock.patch.object(gmail_service, 'ensure_label', lambda *a: 'L'), \
             mock.patch.object(gmail_service, 'add_label', lambda *a: None), \
             mock.patch.object(gmail_service, '_summarize_via_openrouter', no_new_summaries):
            digest = asyncio.run(gmail_service.run_gmail_digest(
                'week', senders, phrase, False, None, mailbox=gmail_service.Mailbox(**fields), understand_from=True,
                hybrid=hybrid))
        return digest, queries

    def test_hint_also_shows_when_only_related_by_meaning_matched(self):
        # Production 2026-12-05: "Vanguard emails" → 0 word matches, 2 loosely related newsletters, no hint.
        digest, _ = self.run_digest('Vanguard emails', related=['r1'])
        self.assertEqual(digest.search_version, 2)
        self.assertEqual(len(digest.topics), 1)  # the full digest path, not the empty one
        self.assertEqual(digest.sender_hint['phrase'], 'from Vanguard')

    def test_no_hint_when_subject_words_matched(self):
        with mock.patch.object(gmail_service, 'sender_hint', side_effect=AssertionError('no hint call')):
            digest = MostWordsTests().run_digest('AI news', gmail_subjects_have_all=True)
        self.assertIsNone(digest.sender_hint)

    def test_vanguard_emails_offers_from_vanguard(self):
        digest, queries = self.run_digest('Vanguard emails')
        self.assertEqual(digest.topics, [])
        self.assertEqual(digest.sender_hint, {'phrase': 'from Vanguard', 'name': 'Vanguard', 'count': 5, 'more': False})
        hint_queries = [q for q in queries if 'from:(vanguard)' in q[0]]
        self.assertEqual(len(hint_queries), 1)
        self.assertNotIn('subject:', hint_queries[0][0])
        self.assertEqual(hint_queries[0][1], gmail_service.SENDER_HINT_LIMIT)

    def test_no_hint_when_nobody_by_that_name(self):
        digest, _ = self.run_digest('Vanguard', vanguard_mail=0)
        self.assertIsNone(digest.sender_hint)

    def test_no_hint_for_sender_searches_or_typed_from_addresses(self):
        digest, queries = self.run_digest('from Vanguard about fees')
        self.assertIsNone(digest.sender_hint)
        digest, queries = self.run_digest('Vanguard', senders=['x@y.com'])
        self.assertIsNone(digest.sender_hint)
        self.assertFalse(any('from:(vanguard)' in q for q, _ in queries))

    def test_long_phrases_are_not_treated_as_names(self):
        with mock.patch.object(gmail_service, 'list_message_ids', side_effect=AssertionError('no call')):
            self.assertIsNone(gmail_service.sender_hint(object(), '2026-12-01', '2026-12-05', 'one two three four five'))
            self.assertIsNone(gmail_service.sender_hint(object(), '2026-12-01', '2026-12-05', 'Vanguard about fees'))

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
from services.sender_phrase import SenderPhrase, best_stored_match, parse_sender_phrase  # noqa: E402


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

    def test_ordinary_topics_use_the_senders_list(self):
        queries, digest, _ = self.run_digest('lessons from failed startups')
        self.assertIn('(from:list.example)', queries[0])
        self.assertIsNone(digest.search_sender)


if __name__ == '__main__':
    unittest.main()

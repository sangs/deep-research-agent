"""Understand "from <sender> about <topic>" in the Newsletter phrase (decision D-19).

"emails from mercer county library about book sales" → search Gmail for
`from:(mercer county library)` instead of the senders list, and use "book sales" as the topic.
Gmail's from: matches the sender's display name as well as the address, every word required
(checked on the owner's mailbox 2026-12-03), so senders that aren't on the list, or that send
through a shared platform (e.g. noreply@libraryaware.com), are still found by name.

When Gmail finds nothing, suggest_sender() offers the closest From name this mailbox has already
stored (summaries and the search index): "Did you mean Daily Dose of DS?".
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from email.utils import parseaddr

from services.db import user_conn
from services.mailboxes import Mailbox

# A sender request must START the phrase, so "lessons from failed startups" stays a topic.
_LEAD = re.compile(
    r'^\s*(?:(?:all|any)\s+)?(?:(?:emails?|e-mails?|newsletters?|mails?|messages?|updates?)\s+)?from\s+(?P<rest>\S.*?)\s*$',
    re.IGNORECASE,
)
# Only these split sender from topic: "on" is common inside names ("… on Tech").
_TOPIC_SPLIT = re.compile(r'\s+(?:about|regarding)\s+', re.IGNORECASE)
_SPOKEN_ADDRESS = re.compile(r'^([\w.+-]+)\s+at\s+([\w-]+(?:\s+dot\s+[\w-]+)+)$', re.IGNORECASE)
_SPOKEN_DOMAIN = re.compile(r'^([\w-]+(?:\s+dot\s+[\w-]+)+)$', re.IGNORECASE)
_ADDRESS_OR_DOMAIN = re.compile(r'^(?:[\w.+-]+@)?[\w-]+(?:\.[\w-]+)+$')
_TRAILING_GENERIC = re.compile(r'\s+(?:newsletters?|emails?|e-mails?|mails?|mailing list|list)$', re.IGNORECASE)

SUGGEST_MIN_SCORE = 0.6

# Decision D-21: words people say around a topic ("all AI emails", "about AI") that aren't in subjects.
_FILLER_NOUN = r'(?:e-?mails?|mails?|newsletters?|messages?|updates?)'
_TOPIC_LEAD = re.compile(
    rf'^(?:(?:all|any|every|my|the|about|regarding)\s+|{_FILLER_NOUN}\s+(?:about|regarding|on)\s+)', re.IGNORECASE)
_TOPIC_TRAIL = re.compile(rf'(?:^|\s+){_FILLER_NOUN}$', re.IGNORECASE)


@dataclass(frozen=True)
class SenderPhrase:
    label: str      # the sender as understood, for the UI ("mercer county library")
    gmail_term: str  # what follows from: in the Gmail query ("(mercer county library)" or an address)
    topic: str      # the rest of the phrase ('' = every email from that sender)


def _clean_words(text: str) -> str:
    text = re.sub(r"['’]s\b", '', text)          # "Linas's" → "Linas"
    text = re.sub(r'[^\w@.+\- ]+', ' ', text)          # nothing that could change the Gmail query
    text = re.sub(r'(^|\s)[-+]+', r'\1', text)         # a leading - or + is a Gmail operator
    return re.sub(r'\s+', ' ', text).strip()


def clean_topic(topic: str) -> str:
    """Drop filler around a topic: "All AI emails" → "AI", "about AI" → "AI", "all emails" → ''.
    A filler noun is dropped only at the end, so "email marketing" stays as it is."""
    text = re.sub(r'\s+', ' ', topic or '').strip()
    while True:
        before = text
        text = _TOPIC_LEAD.sub('', text)
        text = _TOPIC_TRAIL.sub('', text).strip()
        if text == before:
            return text


def parse_sender_phrase(phrase: str) -> SenderPhrase | None:
    """None when the phrase isn't a sender request (then it's an ordinary topic)."""
    m = _LEAD.match(phrase or '')
    if not m:
        return None
    parts = _TOPIC_SPLIT.split(m.group('rest'), maxsplit=1)
    sender = parts[0].strip(' .,:;"\'')
    topic = clean_topic(_clean_words(parts[1])) if len(parts) > 1 else ''

    spoken = _SPOKEN_ADDRESS.match(sender)
    if spoken:
        sender = f"{spoken.group(1)}@{re.sub(r'\s+dot\s+', '.', spoken.group(2), flags=re.IGNORECASE)}"
    elif _SPOKEN_DOMAIN.match(sender):
        sender = re.sub(r'\s+dot\s+', '.', sender, flags=re.IGNORECASE)
    sender = re.sub(r'^the\s+', '', sender, flags=re.IGNORECASE)
    sender = _TRAILING_GENERIC.sub('', sender)
    sender = _clean_words(sender)
    if not sender:
        return None
    if _ADDRESS_OR_DOMAIN.match(sender):
        return SenderPhrase(label=sender.lower(), gmail_term=sender.lower(), topic=topic)
    words = sender.lower()
    return SenderPhrase(label=words, gmail_term=f'({words})', topic=topic)


def _score(query: str, name: str) -> float:
    """Similarity of what was asked for to a stored display name, 0..1."""
    q, n = query.lower(), name.lower()
    if not q or not n:
        return 0.0
    ratio = SequenceMatcher(None, q, n).ratio()
    q_words, n_words = set(q.split()), set(n.split())
    overlap = len(q_words & n_words) / len(q_words) if q_words else 0.0
    return max(ratio, overlap * 0.9)


def best_stored_match(query: str, senders: list[str]) -> dict | None:
    """Pick the stored From line whose display name is closest to `query` (pure; see suggest_sender)."""
    best, best_score = None, 0.0
    for raw in senders:
        name, address = parseaddr(raw)
        name = name.strip() or address
        if not address:
            continue
        s = _score(query, name)
        if s > best_score:
            best, best_score = {'name': name, 'address': address.lower()}, s
    return best if best_score >= SUGGEST_MIN_SCORE else None


async def suggest_sender(mailbox: Mailbox, sender: SenderPhrase) -> dict | None:
    """Closest From name already stored for this mailbox (its own rows only, via row security)."""
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(
            'SELECT DISTINCT sender FROM ('
            ' SELECT sender FROM newsletter_emails WHERE mailbox_id = $1'
            ' UNION SELECT sender FROM newsletter_email_index WHERE mailbox_id = $1) s LIMIT 5000',
            mailbox.id,
        )
    return best_stored_match(sender.label, [r['sender'] for r in rows])

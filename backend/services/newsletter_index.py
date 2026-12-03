"""newsletter_index.py — search index for Newsletter hybrid subject search (design 18).

Table `newsletter_email_index` (drizzle/schema.ts, migration 0013): Gmail metadata, a stemmed
word index of the subject and embeddings, one row per (mailbox, message). Summaries are NOT
stored here (they stay in newsletter_emails, design 18 D5), and nothing is summarized just
to search (D1): a summary vector is added only once a summary exists.

Two groups per search (D2):
- exact ("Matches your words"): Gmail's own subject:(…) match, OR every word of the phrase in
  the subject after English stemming, with misspelt words corrected against the words in the
  candidate subjects (fuzzystrmatch Levenshtein, decision D-10).
- related ("Related by meaning"): the rest, kept when the email's meaning score stands
  Z_MEANING standard deviations above this phrase's average over the candidates (decision D-9).

The 2.0 ≤ z < Z_MEANING band is not shown as matches; its size is logged per search (decision D-11)
and the owner sees it as a review list (decision D-23).

Extension objects are schema-qualified (`extensions.`), as app roles don't have that schema on
their search_path (decision D-6).
"""

import os
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

from services.db import user_conn
from services.embeddings import EMBED_MODEL, EMBED_VERSION, embed_documents, vector_literal
from services.mailboxes import Mailbox

# Decision D-9 (owner, 2026-12-02): z ≥ 2.5; small ranges fall back to an absolute floor.
Z_MEANING = 2.5
BAND_Z = 2.0  # D-11: not shown as matches; listed for the owner's review (D-23)
MIN_CANDIDATES = 30
MEANING_FLOOR = 0.68
RELATED_MAX = 30


def hybrid_switch_on() -> bool:
    """App switch (design 18 D6), the kill switch: NEWSLETTER_HYBRID_ENABLED=true."""
    return os.getenv('NEWSLETTER_HYBRID_ENABLED', '').strip().lower() == 'true'


async def hybrid_enabled(role: str | None) -> bool:
    """The kill switch plus who the owner allowed on /admin (decision D-17).
    ANDed with the user's own toggle by the caller."""
    if not hybrid_switch_on():
        return False
    from services.feature_access import allowed
    return await allowed('newsletter_hybrid', role)


def document_text(subject: str, snippet: str) -> str:
    return f'{subject}\n{snippet}'.strip()


def _email_date_ms(date_header: str) -> int | None:
    try:
        return int(parsedate_to_datetime(date_header).timestamp() * 1000)
    except Exception:
        return None


async def missing_ids(mailbox: Mailbox, ids: list[str]) -> list[str]:
    """Ids with no index row under the current EMBED_VERSION."""
    if not ids:
        return []
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(
            'SELECT message_id FROM newsletter_email_index '
            'WHERE mailbox_id = $1 AND message_id = ANY($2::text[]) AND embed_version = $3',
            mailbox.id, ids, EMBED_VERSION,
        )
    have = {r['message_id'] for r in rows}
    return [i for i in ids if i not in have]


async def index_emails(mailbox: Mailbox, emails: list[dict]) -> int:
    """Embed and upsert `emails` (dicts with id, from, subject, snippet, date and an optional
    summary). Returns the number written."""
    if not emails:
        return 0
    subject_vecs = await embed_documents([document_text(e['subject'], e['snippet']) for e in emails])
    with_summary = [i for i, e in enumerate(emails) if e.get('summary')]
    summary_vecs = await embed_documents([emails[i]['summary'] for i in with_summary])
    summary_by_index = dict(zip(with_summary, summary_vecs))
    now = int(time.time() * 1000)
    rows = [
        (mailbox.id, e['id'], e.get('from', ''), e['subject'], e.get('snippet', ''), _email_date_ms(e.get('date', '')),
         vector_literal(subject_vecs[i]),
         vector_literal(summary_by_index[i]) if i in summary_by_index else None,
         EMBED_MODEL, EMBED_VERSION, now)
        for i, e in enumerate(emails)
    ]
    async with user_conn(mailbox.user_id) as conn:
        await conn.executemany(
            'INSERT INTO newsletter_email_index (mailbox_id, message_id, sender, subject, snippet, email_date, '
            'subject_vec, summary_vec, embed_model, embed_version, created_at, updated_at) '
            'VALUES ($1, $2, $3, $4, $5, $6, $7::extensions.vector, $8::extensions.vector, $9, $10, $11, $11) '
            'ON CONFLICT (mailbox_id, message_id) DO UPDATE SET sender = EXCLUDED.sender, subject = EXCLUDED.subject, '
            'snippet = EXCLUDED.snippet, email_date = EXCLUDED.email_date, subject_vec = EXCLUDED.subject_vec, '
            'summary_vec = EXCLUDED.summary_vec, embed_model = EXCLUDED.embed_model, '
            'embed_version = EXCLUDED.embed_version, updated_at = EXCLUDED.updated_at',
            rows,
        )
    return len(rows)


async def add_summary_vectors(mailbox: Mailbox, emails: list[dict]) -> int:
    """After summaries are saved: add summary vectors to index rows that lack one.
    Best effort by design (callers catch). Only rows already in the index are touched."""
    with_summary = {e['id']: e['summary'] for e in emails if e.get('summary')}
    if not with_summary:
        return 0
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(
            'SELECT message_id FROM newsletter_email_index WHERE mailbox_id = $1 AND message_id = ANY($2::text[]) '
            'AND embed_version = $3 AND summary_vec IS NULL',
            mailbox.id, list(with_summary), EMBED_VERSION,
        )
    ids = [r['message_id'] for r in rows]
    if not ids:
        return 0
    vecs = await embed_documents([with_summary[i] for i in ids])
    now = int(time.time() * 1000)
    async with user_conn(mailbox.user_id) as conn:
        await conn.executemany(
            'UPDATE newsletter_email_index SET summary_vec = $3::extensions.vector, updated_at = $4 '
            'WHERE mailbox_id = $1 AND message_id = $2 AND embed_version = $5',
            [(mailbox.id, i, vector_literal(v), now, EMBED_VERSION) for i, v in zip(ids, vecs)],
        )
    return len(ids)


# Typo correction (decision D-10): only words of ≥ 5 letters that match no candidate subject
# after stemming; ≤ 1 edit for 5–7 letters, ≤ 2 for 8+.
_CORRECT_SQL = """
WITH vocab AS (
  SELECT DISTINCT lower(w) AS w
  FROM newsletter_email_index i, regexp_split_to_table(i.subject, '[^[:alnum:]]+') AS w
  WHERE i.mailbox_id = $1 AND i.message_id = ANY($2::text[]) AND length(w) >= 3
), q AS (
  SELECT ord, lower(word) AS word FROM unnest($3::text[]) WITH ORDINALITY AS t(word, ord)
)
SELECT q.ord, q.word,
  numnode(plainto_tsquery('english', q.word)) = 0
    OR length(q.word) < 5
    OR EXISTS (SELECT 1 FROM newsletter_email_index i
               WHERE i.mailbox_id = $1 AND i.message_id = ANY($2::text[])
                 AND i.subject_tsv @@ plainto_tsquery('english', q.word)) AS known,
  (SELECT v.w FROM vocab v
   WHERE extensions.levenshtein_less_equal(q.word, v.w, CASE WHEN length(q.word) >= 8 THEN 2 ELSE 1 END)
         <= CASE WHEN length(q.word) >= 8 THEN 2 ELSE 1 END
   ORDER BY extensions.levenshtein(q.word, v.w), v.w
   LIMIT 1) AS suggestion
FROM q ORDER BY q.ord
"""

# One query: exact flags, meaning scores, per-phrase z-scores (design 18 §5.4 as changed by D-9, D-10).
_TIERS_SQL = """
WITH c AS (
  SELECT message_id, subject, sender, email_date, subject_tsv, subject_vec, summary_vec
  FROM newsletter_email_index
  WHERE mailbox_id = $1 AND message_id = ANY($2::text[]) AND embed_version = $3
), s AS (
  SELECT message_id, subject, sender, email_date,
         (subject_tsv @@ websearch_to_tsquery('english', $4) OR message_id = ANY($5::text[])) AS exact,
         GREATEST(1 - (subject_vec OPERATOR(extensions.<=>) $6::extensions.vector),
                  COALESCE(1 - (summary_vec OPERATOR(extensions.<=>) $6::extensions.vector), 0)) AS meaning
  FROM c
)
SELECT message_id, subject, sender, email_date, exact, meaning,
       (meaning - avg(meaning) OVER ()) / NULLIF(stddev_samp(meaning) OVER (), 0) AS z,
       count(*) OVER () AS n
FROM s
"""


@dataclass
class Tiers:
    exact: list[str] = field(default_factory=list)       # Gmail order (newest first)
    related: list[str] = field(default_factory=list)     # best match first
    scores: dict[str, float] = field(default_factory=dict)  # meaning score per shown email
    corrected_phrase: str | None = None                  # set when a word was corrected
    band_size: int = 0                                   # D-11: 2.0 ≤ z < Z_MEANING, not shown as matches
    band: list[dict] = field(default_factory=list)       # D-23: those emails, highest z first


async def correct_phrase(mailbox: Mailbox, candidate_ids: list[str], phrase: str) -> str | None:
    words = [w for w in phrase.split() if w.strip()]
    if not words or not candidate_ids:
        return None
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(_CORRECT_SQL, mailbox.id, candidate_ids, words)
    out, changed = [], False
    for r in rows:
        if not r['known'] and r['suggestion'] and r['suggestion'] != r['word']:
            out.append(r['suggestion'])
            changed = True
        else:
            out.append(words[r['ord'] - 1])
    return ' '.join(out) if changed else None


async def hybrid_tiers(
    mailbox: Mailbox,
    candidate_ids: list[str],
    gmail_exact_ids: list[str],
    phrase: str,
    corrected: str | None,
    query_vec: list[float],
) -> Tiers:
    """Split the candidates (Gmail order) into the two groups. `corrected` comes from
    correct_phrase(); `query_vec` embeds the phrase actually searched (corrected if set).
    Gmail's own exact matches are always in `exact`, even if they're outside the candidates
    or not indexed (covers the 500 cap)."""
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(
            _TIERS_SQL, mailbox.id, candidate_ids, EMBED_VERSION, corrected or phrase, gmail_exact_ids,
            vector_literal(query_vec),
        )
    exact_set = set(gmail_exact_ids) | {r['message_id'] for r in rows if r['exact']}
    in_candidates = set(candidate_ids)
    # Newest first: candidates keep Gmail's order; Gmail exact matches beyond the candidate cap follow.
    exact = [m for m in candidate_ids if m in exact_set] + [m for m in gmail_exact_ids if m not in in_candidates]

    n = rows[0]['n'] if rows else 0
    related_rows, band_rows, band = [], [], 0
    for r in rows:
        if r['exact']:
            continue
        z = r['z']
        if n >= MIN_CANDIDATES and z is not None:
            if z >= Z_MEANING:
                related_rows.append(r)
            elif z >= BAND_Z:
                band += 1
                band_rows.append(r)
        elif r['meaning'] >= MEANING_FLOOR:
            related_rows.append(r)
    related_rows.sort(key=lambda r: r['meaning'], reverse=True)
    related = [r['message_id'] for r in related_rows[:RELATED_MAX]]
    shown = exact_set | set(related)
    return Tiers(
        exact=exact,
        related=related,
        scores={r['message_id']: float(r['meaning']) for r in rows if r['message_id'] in shown},
        corrected_phrase=corrected,
        band_size=band,
        band=[{'message_id': r['message_id'], 'subject': r['subject'], 'sender': r['sender'],
               'email_date': r['email_date'], 'meaning': float(r['meaning']), 'z': float(r['z'])}
              for r in sorted(band_rows, key=lambda r: r['z'], reverse=True)],
    )

"""newsletter_store.py — per-email newsletter store (scale-out Phase 1).

Each email is summarized once and reused by every later digest run that
includes it (see architecture/features/13-newsletter-scale-out-plan-2026-10-20.md).
Table `newsletter_emails` is defined in drizzle/schema.ts (migration 0005).

Which emails belong to a run still comes from Gmail on every run, so emails
deleted or moved out of the range drop out on their own. Topic grouping is
not stored: it depends on the set of emails in a run.

Phase C: rows belong to one mailbox (Gmail message ids are unique per mailbox
only) and are read and written as that mailbox's user, so row security keeps
every user to their own inbox's summaries.
"""

import time

from services.db import user_conn, worker_conn
from services.mailboxes import Mailbox

RETENTION_DAYS = 90  # rows older than this are purged; re-summarized if requested again


async def load_emails(mailbox: Mailbox, message_ids: list[str], summary_version: int) -> dict[str, dict]:
    """Stored emails for `message_ids` whose summary is current, keyed by message id.

    Returned dicts use the same keys as fetch_emails() (body is empty: it isn't stored).
    """
    if not message_ids:
        return {}
    async with user_conn(mailbox.user_id) as conn:
        rows = await conn.fetch(
            'SELECT message_id, sender, subject, date_header, snippet, links, summary FROM newsletter_emails '
            'WHERE mailbox_id = $1 AND message_id = ANY($2::text[]) AND summary_version = $3',
            mailbox.id, message_ids, summary_version,
        )
    return {
        r['message_id']: {
            'id':      r['message_id'],
            'from':    r['sender'],
            'subject': r['subject'],
            'date':    r['date_header'],
            'snippet': r['snippet'],
            'links':   list(r['links']),
            'body':    '',
            'summary': r['summary'],
        }
        for r in rows
    }


async def save_emails(mailbox: Mailbox, emails: list[dict], summary_version: int) -> None:
    """Upsert emails that have a `summary`. Emails without one (the summary call
    failed) are not stored, so the next run retries them."""
    rows = [
        (mailbox.id, e['id'], e['from'], e['subject'], e['date'], e['snippet'], e['links'], e['summary'],
         summary_version, int(time.time() * 1000))
        for e in emails if e.get('summary')
    ]
    if not rows:
        return
    async with user_conn(mailbox.user_id) as conn:
        await conn.executemany(
            'INSERT INTO newsletter_emails '
            '(mailbox_id, message_id, sender, subject, date_header, snippet, links, summary, summary_version, created_at) '
            'VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) '
            'ON CONFLICT (mailbox_id, message_id) DO UPDATE SET sender = EXCLUDED.sender, subject = EXCLUDED.subject, '
            'date_header = EXCLUDED.date_header, snippet = EXCLUDED.snippet, links = EXCLUDED.links, '
            'summary = EXCLUDED.summary, summary_version = EXCLUDED.summary_version, created_at = EXCLUDED.created_at',
            rows,
        )


async def purge_expired() -> int:
    """Delete rows older than RETENTION_DAYS, across all mailboxes. Returns the number deleted."""
    cutoff = int((time.time() - RETENTION_DAYS * 86400) * 1000)
    async with worker_conn('newsletter') as conn:
        status = await conn.execute('DELETE FROM newsletter_emails WHERE created_at < $1', cutoff)
        # Search index rows (design 18) follow the same retention.
        await conn.execute('DELETE FROM newsletter_email_index WHERE created_at < $1', cutoff)
    return int(status.split()[-1])

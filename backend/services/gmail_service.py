"""gmail_service.py — Gmail newsletter digest for the News Hub Newsletter panel.

Extracted and adapted from gmail_tool.py (standalone CLI project).

Key differences from the original CLI tool:
  - No argparse / draft creation / HTML email builder / terminal output
  - NLP clustering (sentence-transformers, spaCy, scikit-learn) replaced by
    LLM topic clustering via OpenRouter — no heavy NLP dependencies needed
  - Summarization via OpenRouter instead of the Anthropic SDK directly
  - Fully async-compatible (sync Gmail API calls wrapped in asyncio.to_thread)
  - Returns NewsDigest Pydantic model — same schema as all other News Hub tabs

Phase C (design 15): every run uses the requesting user's own connected mailbox
(services/mailboxes.py; refresh token envelope-encrypted with Cloud KMS). The
single-token loader get_gmail_service() below is legacy: the app no longer calls
it; it stays for backend/scripts/refresh_gmail_token.sh (kept as a fallback).

Legacy auth setup (one-time local step, refresh script only):
  1. Download credentials.json from Google Cloud Console → APIs & Services → Credentials
     (OAuth 2.0 Client ID, type: Desktop app)
  2. Set GMAIL_CREDENTIALS_PATH in .env.local (default: ~/credentials.json)
  3. Set GMAIL_TOKEN_PATH in .env.local (default: ~/gmail_token.json)
  4. Run once to authorize:
       cd backend && uv run python -c "from services.gmail_service import get_gmail_service; get_gmail_service()"
     A browser window opens — sign in and grant access.
  5. The token is saved to GMAIL_TOKEN_PATH and auto-refreshed on every subsequent call.

Token renewal (if you see "invalid_grant: Bad Request"):
  The stored refresh token has been revoked or expired. This happens when your Google
  account password changes, you revoke access in Google Account settings, or the token
  has not been used for more than 6 months.
  Fix: delete the old token and re-run the auth flow:
       rm ~/gmail_token.json   # or the path set in GMAIL_TOKEN_PATH
       cd backend && uv run python -c "from services.gmail_service import get_gmail_service; get_gmail_service()"

Label behaviour (unchanged from original):
  - Every matched email is tagged [gmail-ai-digested] (informational only, reruns are safe)
  - The tag does NOT exclude emails from future runs
"""

import asyncio
import base64
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Awaitable
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import httpx
from dotenv import load_dotenv

from models.schemas import BelowCutoffItem, NewsDigest, TopicCluster, ArticleItem
from tools.date_utils import resolve_date_range, format_header_date, format_range_label, now_iso, resolve_tz
from tools.news_tools import load_sources
from services.llm import chat_completion, describe_llm_error, reply_text
from services.gmail_organizer import ensure_label, add_label
from services import ingest, mailboxes, newsletter_index, newsletter_store
from services.embeddings import embed_query
from services.sender_phrase import clean_topic, parse_sender_phrase, suggest_sender
from services.mailboxes import Mailbox, MailboxError

load_dotenv()

OPENROUTER_API_KEY = os.getenv('OPENROUTER_API_KEY', '')
MODEL = '~google/gemini-flash-latest'
# Version of the stored per-email summaries (services/newsletter_store.py).
# Bump when the summary prompt or model changes: older rows are then
# re-summarized as runs touch them.
SUMMARY_VERSION = 1

# Gmail label constants
DIGESTED_LABEL = 'gmail-ai-digested'   # applied to every matched email
DIGEST_FOLDER  = 'Digest'              # used by standalone tool; kept for reference

# Scale guardrails — a "past month" pull across many senders can return
# hundreds of emails; these bound the work done per digest run.
MAX_EMAILS_FETCH   = 500  # hard cap on emails fetched per digest run
CLUSTER_BATCH_SIZE = 50   # topic-clustering LLM calls are split into batches of
                           # this size (see _cluster_via_llm_batched) instead of
                           # falling back to by-source grouping above a threshold —
                           # keeps every LLM prompt small regardless of total email
                           # count while still honoring an explicit "By topic" choice

# Gmail OAuth scopes — modify permission allows labelling matched emails
SCOPES = ['https://www.googleapis.com/auth/gmail.modify']

# URL patterns to skip when picking a citation link (tracking/management links)
_URL_SKIP = (
    'unsubscribe', 'optout', 'opt-out', 'manage', 'preferences',
    'pixel', 'beacon', 'track', 'click.', 'open.', 'list-manage',
    'mailchimp', 'sendgrid', 'constantcontact', 'campaign-archive',
    '.gif', '.png', '.jpg', '.ico', 'mailto:', 'feedback=', '/fb/',
)

# Zero-width / invisible Unicode chars injected by ESP platforms (e.g. Beehiiv)
_ZW_CHARS = re.compile(
    r'[\u034f\u200b\u200c\u200d\u200e\u200f\u00ad\ufeff'
    r'\u2028\u2029\u00a0]'
)
_HTML_ENTITIES = {
    '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"',
    '&#39;': "'", '&nbsp;': ' ', '&apos;': "'",
}
_HTML_ENTITY_RE = re.compile('|'.join(re.escape(k) for k in _HTML_ENTITIES))


# ═══════════════════════════════════════════════════════════════════════════
# PATHS
# ═══════════════════════════════════════════════════════════════════════════

def _credentials_path() -> Path:
    return Path(os.getenv('GMAIL_CREDENTIALS_PATH', str(Path.home() / 'credentials.json')))


def _token_path() -> Path:
    return Path(os.getenv('GMAIL_TOKEN_PATH', str(Path.home() / 'gmail_token.json')))


# ═══════════════════════════════════════════════════════════════════════════
# AUTH
# ═══════════════════════════════════════════════════════════════════════════

GMAIL_RECONNECT_FIX = 'reconnect Gmail on the Account page'


def describe_gmail_error(exc: Exception) -> str:
    """Plain-language reason for a Gmail failure, with the fix when there is one.

    The usual one is a revoked grant (the user removed the app's access at
    Google, or changed their password): the mailbox then needs reconnecting.
    """
    text = str(exc)
    if isinstance(exc, MailboxError):
        return text
    if 'invalid_grant' in text or type(exc).__name__ == 'RefreshError':
        return f'Gmail access was removed or has expired. To fix: {GMAIL_RECONNECT_FIX}.'
    if isinstance(exc, FileNotFoundError):
        return text
    return f'Gmail request failed ({type(exc).__name__}: {text[:200]})'


def get_gmail_service():
    """LEGACY (before Phase C): the single owner token. Used only by
    scripts/refresh_gmail_token.sh; the app uses mailboxes.gmail_service(mailbox).

    Return an authenticated Gmail API service object.

    Auth resolution order (first match wins):
      1. GMAIL_TOKEN_JSON env var — JSON string of the token (Railway / production)
      2. GMAIL_TOKEN_PATH file    — local filesystem token (local dev, default ~/gmail_token.json)

    If neither exists, falls back to InstalledAppFlow (opens browser — local dev only).

    Token refresh is handled automatically by google-auth. On Railway the refreshed
    token lives in memory only; the GMAIL_TOKEN_JSON env var does not need updating
    because the refresh_token itself does not expire unless revoked.
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    token_json_env = os.getenv('GMAIL_TOKEN_JSON', '').strip()
    creds_json_env = os.getenv('GMAIL_CREDENTIALS_JSON', '').strip()
    token_path = _token_path()
    creds_path = _credentials_path()

    # ── Load token ────────────────────────────────────────────────────────────
    creds = None
    if token_json_env:
        # Production: token stored as env var JSON string
        creds = Credentials.from_authorized_user_info(json.loads(token_json_env), SCOPES)
    elif token_path.exists():
        # Local dev: token stored as file
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    # ── Refresh or run initial OAuth flow ─────────────────────────────────────
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            # Auto-refresh using stored refresh_token (works on Railway)
            creds.refresh(Request())
            # Persist refreshed token locally if running with file-based auth
            if not token_json_env and token_path.exists():
                token_path.write_text(creds.to_json())
        else:
            # Initial OAuth flow — local dev only (requires browser)
            if creds_json_env:
                import tempfile
                with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
                    f.write(creds_json_env)
                    tmp_creds_path = f.name
                flow = InstalledAppFlow.from_client_secrets_file(tmp_creds_path, SCOPES)
                Path(tmp_creds_path).unlink(missing_ok=True)
            elif creds_path.exists():
                flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            else:
                raise FileNotFoundError(
                    'Gmail token not found. '
                    'On Railway: set the GMAIL_TOKEN_JSON environment variable '
                    '(copy ~/gmail_token.json contents from your local machine). '
                    f'On local dev: place gmail_token.json at {token_path} and run the one-time OAuth flow.'
                )
            creds = flow.run_local_server(port=0)
            token_path.write_text(creds.to_json())

    return build('gmail', 'v1', credentials=creds)


# ═══════════════════════════════════════════════════════════════════════════
# TEXT / URL HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def _clean_snippet(text: str) -> str:
    """Strip invisible Unicode padding chars and decode common HTML entities."""
    text = _ZW_CHARS.sub('', text)
    text = re.sub(
        r'&(?:#8204|#8203|#x200[bcdefBCDEF]|zwnj|zwsp|zwj|#x034f|#847);',
        '', text, flags=re.IGNORECASE,
    )
    text = _HTML_ENTITY_RE.sub(lambda m: _HTML_ENTITIES[m.group()], text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


def decode_body(payload) -> str:
    """Recursively extract plain-text (preferred) or stripped HTML body."""
    mime      = payload.get('mimeType', '')
    body_data = payload.get('body', {}).get('data', '')

    if mime == 'text/plain' and body_data:
        return base64.urlsafe_b64decode(body_data).decode('utf-8', errors='replace')

    if mime == 'text/html' and body_data:
        raw  = base64.urlsafe_b64decode(body_data).decode('utf-8', errors='replace')
        text = re.sub(r'<style[^>]*>.*?</style>', ' ', raw,  flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<script[^>]*>.*?</script>', ' ', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s{3,}', '\n\n', text)
        return text.strip()

    if 'parts' in payload:
        plain_parts, html_parts = [], []
        for part in payload['parts']:
            result = decode_body(part)
            if result:
                (plain_parts if part.get('mimeType') == 'text/plain' else html_parts).append(result)
        plain_text = '\n\n'.join(plain_parts)
        html_text  = '\n\n'.join(html_parts)
        # Newsletters pad their text/plain with zero-width chars to hit quota —
        # strip them BEFORE the length check so we don't discard the full HTML body.
        plain_meaningful = _ZW_CHARS.sub('', plain_text).strip()
        if plain_meaningful and len(plain_meaningful) >= 200:
            return plain_text
        return html_text or plain_text

    return ''


# Trailing characters a plain-text URL regex can't distinguish from real URL
# content when the source is markdown — e.g. the ')' closing a markdown link
# '[text](url)', the '**' closing a bold span around one, or a bold-wrapped
# colon immediately after a link ('...(url)**:**'). Never legitimate at the
# very end of a real destination URL.
_TRAILING_MD_PUNCT = ')*:'


def _trim_trailing_markdown_junk(url: str) -> str:
    """Iteratively strip trailing markdown-syntax punctuation a plain-text URL
    regex can't tell apart from real URL characters. Many newsletters (this
    one included) write their body in markdown, so this is a common,
    sender-agnostic source of malformed extracted URLs, not a one-off —
    e.g. '**[Join the Hackathon](https://x.com/r/vd8agqk)**' extracts as
    'https://x.com/r/vd8agqk)**' without this.

    A trailing ')' is only stripped while UNBALANCED (more ')' than '(' in
    the string) — a URL that legitimately contains a matched parenthesis in
    its own path (e.g. a Wikipedia disambiguation link) is left untouched.
    '*' and ':' are always stripped from the end — neither is ever a
    legitimate final character of a real destination URL.
    """
    while url and url[-1] in _TRAILING_MD_PUNCT:
        if url[-1] == ')' and url.count(')') <= url.count('('):
            break  # balanced trailing paren — genuinely part of the URL
        url = url[:-1]
    return url


def extract_urls(text: str) -> list[str]:
    """Extract http(s) URLs from plain text, filtering out tracking/utility links.

    Decodes HTML entities (e.g. a visible-URL anchor text containing literal
    &amp;) so this matches extract_hrefs()'s already-decoded output — without
    this, the same destination URL can enter `links` twice in two differently
    encoded forms (one from each extractor), both surviving dedup_key() as
    distinct entries, and a mangled `&amp;amp;`-containing variant could win
    pick_primary_link()'s scoring and become a broken clickable article link.
    """
    raw = re.findall(r'https?://[^\s<>"{}|\\^`\[\]]*[^\s<>"{}|\\^`\[\].,;:!?]', text)
    decoded = [_HTML_ENTITY_RE.sub(lambda m: _HTML_ENTITIES[m.group()], u) for u in raw]
    trimmed = [_trim_trailing_markdown_junk(u) for u in decoded]
    return [u for u in trimmed if not any(s in u.lower() for s in _URL_SKIP)]


_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)


def extract_hrefs(payload) -> list[str]:
    """Recursively extract href="..." URLs from raw HTML MIME parts.

    decode_body() strips all HTML tags (including anchor hrefs) before
    extract_urls() ever sees the text, so styled newsletters whose CTA links
    live only in an href attribute (visible text like "Read more" or an emoji
    label, not the URL itself — e.g. AlphaSignal) lose their links entirely.
    This walks the payload tree independently, before tag-stripping, so those
    hrefs survive.
    """
    mime      = payload.get('mimeType', '')
    body_data = payload.get('body', {}).get('data', '')
    hrefs: list[str] = []

    if mime == 'text/html' and body_data:
        raw = base64.urlsafe_b64decode(body_data).decode('utf-8', errors='replace')
        for href in _HREF_RE.findall(raw):
            href = _HTML_ENTITY_RE.sub(lambda m: _HTML_ENTITIES[m.group()], href)
            href = _trim_trailing_markdown_junk(href)
            if not href.lower().startswith(('http://', 'https://')):
                continue  # skip mailto:, tel:, #anchor, javascript: etc.
            if any(s in href.lower() for s in _URL_SKIP):
                continue
            hrefs.append(href)

    if 'parts' in payload:
        for part in payload['parts']:
            hrefs.extend(extract_hrefs(part))

    return hrefs


# Cosmetic query params that don't distinguish one link's destination from
# another (safe to ignore for dedup). Anything else — e.g. AlphaSignal's
# `lid=` — is kept, since some senders wrap every distinct article behind an
# identical-path click-tracking redirector (`app.alphasignal.ai/c?...lid=X`)
# and put the only distinguishing signal in the query string.
_COSMETIC_QUERY_PARAMS = {
    'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term',
    'ref', 'referrer', 'fbclid', 'gclid', 'mc_cid', 'mc_eid',
}


def dedup_key(url: str) -> str:
    """Normalize a URL for deduplication — strips cosmetic tracking params
    but preserves other query params that may carry real link identity.

    Decodes HTML entities defensively before parsing, so two encodings of the
    same URL (one raw, one already-decoded) still normalize to the same key
    even if some future extraction path forgets to decode at the source —
    extract_urls() decodes at the source already; this is defense-in-depth.
    """
    url = _HTML_ENTITY_RE.sub(lambda m: _HTML_ENTITIES[m.group()], url)
    parsed = urlparse(url)
    kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in _COSMETIC_QUERY_PARAMS]
    query = urlencode(kept)
    return urlunparse(parsed._replace(query=query, fragment='')).rstrip('/')


def pick_primary_link(urls: list[str]) -> str:
    """Return the most article-like URL — prefers longer path+query, deduplicates.

    Path+query (not path alone) is the scoring signal because click-tracking
    redirectors often share one short path across every article ('/c') and
    encode the real distinguishing identity in the query string.
    """
    seen, unique = set(), []
    for u in urls:
        norm = dedup_key(u)
        if norm not in seen:
            seen.add(norm)
            unique.append(u)
    if not unique:
        return ''
    def specificity(u: str) -> int:
        p = urlparse(u)
        return len(p.path.strip('/')) + len(p.query)
    meaningful = [u for u in unique if specificity(u) > 3]
    candidates = meaningful or unique
    return max(candidates, key=specificity)


def sender_display(from_header: str) -> str:
    """Extract the display name from a From header ('Name <email@domain.com>')."""
    m = re.match(r'^"?([^"<]+)"?\s*<', from_header)
    if m:
        return m.group(1).strip()
    m2 = re.match(r'^([^@]+)@', from_header)
    if m2:
        return m2.group(1).strip()
    return from_header.strip()


# ═══════════════════════════════════════════════════════════════════════════
# LABEL MANAGEMENT
# ═══════════════════════════════════════════════════════════════════════════

# Label writes live in services/gmail_organizer.py (the only module allowed to
# change Gmail; guarded and tested).


# ═══════════════════════════════════════════════════════════════════════════
# EMAIL FETCHING
# ═══════════════════════════════════════════════════════════════════════════

def build_query(start_iso: str, end_iso: str, senders: list[str], subject_kw: str) -> str:
    """Build a Gmail search query string from ISO datetime strings and filters.

    Uses epoch timestamps for after:/before: to avoid locale date-format issues.
    Does NOT exclude [gmail-ai-digested] emails — reruns always see the same set.
    """
    try:
        start_epoch = int(datetime.fromisoformat(start_iso).timestamp())
        end_epoch   = int(datetime.fromisoformat(end_iso).timestamp())
    except Exception:
        # Fallback: treat as YYYY-MM-DD
        start_epoch = int(datetime.strptime(start_iso[:10], '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())
        end_epoch   = int(datetime.strptime(end_iso[:10], '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()) + 86400

    parts = [f'after:{start_epoch}', f'before:{end_epoch}']

    if senders:
        from_clause = ' OR '.join(f'from:{s.strip()}' for s in senders)
        parts.append(f'({from_clause})')

    if subject_kw:
        parts.append(f'subject:({subject_kw})')

    return ' '.join(parts)


GMAIL_BATCH_SIZE = 50  # messages.get calls per Gmail batch request (Google recommends <= 50)


METADATA_HEADERS = ['Subject', 'From', 'Date']


def _get_messages_batched(service, ids: list[str], fmt: str = 'full') -> dict[str, dict]:
    """Fetch messages using Gmail batch HTTP requests (one round trip per
    GMAIL_BATCH_SIZE messages instead of one per message). Messages that fail
    inside a batch (e.g. per-user rate limit) are retried one by one.
    fmt='metadata' returns only the Subject/From/Date headers and the snippet."""
    fetched: dict[str, dict] = {}
    failed: list[str] = []
    extra = {'metadataHeaders': METADATA_HEADERS} if fmt == 'metadata' else {}

    def on_response(request_id, response, exception):
        if exception is None:
            fetched[request_id] = response
        else:
            failed.append(request_id)

    for i in range(0, len(ids), GMAIL_BATCH_SIZE):
        batch = service.new_batch_http_request(callback=on_response)
        for mid in ids[i:i + GMAIL_BATCH_SIZE]:
            batch.add(service.users().messages().get(userId='me', id=mid, format=fmt, **extra), request_id=mid)
        batch.execute()
    for mid in failed:
        try:
            fetched[mid] = service.users().messages().get(userId='me', id=mid, format=fmt, **extra).execute()
        except Exception:
            pass  # skipped; the email simply isn't in this digest
    return fetched


SENDER_HINT_MAX_WORDS = 4
SENDER_HINT_LIMIT = 100


def sender_hint(service, start_iso: str, end_iso: str, phrase: str) -> dict | None:
    """Decision D-25: how many emails in the range came FROM a sender named like the topic phrase.

    Only counts (one Gmail list call, no fetch, no LLM). None when the phrase isn't a plausible
    sender name or nobody matched. Sync — call via asyncio.to_thread.
    """
    if len(phrase.split()) > SENDER_HINT_MAX_WORDS:
        return None
    sp = parse_sender_phrase(f'from {phrase}')
    if not sp or sp.topic:  # "x about y" is not a bare name
        return None
    ids, more = list_message_ids(service, build_query(start_iso, end_iso, [sp.gmail_term], ''),
                                 max_results=SENDER_HINT_LIMIT)
    if not ids:
        return None
    return {'phrase': f'from {phrase}', 'name': phrase, 'count': len(ids), 'more': more}


def list_message_ids(service, query: str, max_results: int = MAX_EMAILS_FETCH) -> tuple[list[str], bool]:
    """IDs of the messages matching query, newest first (sync — call via asyncio.to_thread).

    Returns (ids, truncated). `truncated` is True only when more matching
    messages existed beyond max_results (Gmail returned another page). Gmail's
    resultSizeEstimate is NOT used: it is capped at 201 for multi-page results
    and is wrong in both directions (measured 2026-10-20: 201 shown vs 143 and
    vs 436 actual), which produced false "118 of 201" warnings.
    """
    messages, page_token, truncated = [], None, False
    while True:
        kwargs = {'userId': 'me', 'q': query, 'maxResults': min(max_results, 100)}
        if page_token:
            kwargs['pageToken'] = page_token
        resp = service.users().messages().list(**kwargs).execute()
        messages.extend(resp.get('messages', []))
        page_token = resp.get('nextPageToken')
        if len(messages) >= max_results:
            truncated = bool(page_token) or len(messages) > max_results
            break
        if not page_token:
            break
    return [m['id'] for m in messages[:max_results]], truncated


MOST_WORDS_MAX = 6


def most_words_match(service, base_query: str, phrase: str) -> tuple[list[str], list[str]]:
    """Decision D-24, for when no subject has every word of `phrase`: the emails whose subject has
    the most of its words (one Gmail search per word, one after the other in this thread, as the
    client isn't thread-safe). Returns (ids in first-found order, the words those subjects have).
    ([], []) for a one-word phrase or when no word matches."""
    # Plain words only: a leading - or + would be a Gmail operator.
    words = list(dict.fromkeys(w for w in (t.lstrip('-+').strip('.') for t in re.findall(r'[\w@.+-]+', phrase)) if w))
    words = words[:MOST_WORDS_MAX]
    if len(words) < 2:
        return [], []
    hits: dict[str, set[str]] = {}
    for w in words:
        ids, _ = list_message_ids(service, f'{base_query} subject:({w})')
        for i in ids:
            hits.setdefault(i, set()).add(w)
    if not hits:
        return [], []
    best = max(len(v) for v in hits.values())
    chosen = [i for i, v in hits.items() if len(v) == best]
    used = {w for i in chosen for w in hits[i]}
    return chosen, [w for w in words if w in used]


def fetch_metadata_by_id(service, ids: list[str]) -> list[dict]:
    """Subject, sender, date and snippet for `ids` (no bodies), keeping their order
    (sync — call via asyncio.to_thread). Used to index emails for hybrid search."""
    by_id = _get_messages_batched(service, ids, fmt='metadata')
    out = []
    for mid in ids:
        m = by_id.get(mid)
        if m is None:
            continue
        headers = {h['name'].lower(): h['value'] for h in m.get('payload', {}).get('headers', [])}
        out.append({
            'id':      mid,
            'subject': headers.get('subject', '(no subject)'),
            'from':    headers.get('from', ''),
            'date':    headers.get('date', ''),
            'snippet': _clean_snippet(m.get('snippet', '')),
        })
    return out


def fetch_emails_by_id(service, ids: list[str]) -> list[dict]:
    """Fetch and parse full emails for `ids`, keeping their order (sync — call
    via asyncio.to_thread). Emails that can't be fetched are skipped."""
    full_by_id = _get_messages_batched(service, ids)
    emails = []
    for mid in ids:  # keep Gmail's order (newest first)
        full = full_by_id.get(mid)
        if full is None:
            continue
        headers = {h['name'].lower(): h['value'] for h in full['payload'].get('headers', [])}
        body    = decode_body(full['payload'])
        links   = extract_urls(body) + extract_urls(full.get('snippet', '')) + extract_hrefs(full['payload'])
        emails.append({
            'id':      mid,
            'subject': headers.get('subject', '(no subject)'),
            'from':    headers.get('from', ''),
            'date':    headers.get('date', ''),
            'body':    _clean_snippet(body),
            'snippet': _clean_snippet(full.get('snippet', '')),
            'links':   links,
        })
    return emails


# ═══════════════════════════════════════════════════════════════════════════
# SOURCE GROUPING (by-source mode — no LLM needed)
# ═══════════════════════════════════════════════════════════════════════════

def _group_by_source(emails: list[dict]) -> tuple[list[list[int]], list[str]]:
    """Group email indices by sender display name, sorted by count desc."""
    groups: dict[str, list[int]] = {}
    for i, e in enumerate(emails):
        name = sender_display(e['from'])
        groups.setdefault(name, []).append(i)
    sorted_groups = sorted(groups.items(), key=lambda x: len(x[1]), reverse=True)
    return [idxs for _, idxs in sorted_groups], [name for name, _ in sorted_groups]


# ═══════════════════════════════════════════════════════════════════════════
# LLM CLUSTERING (replaces sentence-transformers + spaCy + scikit-learn)
# ═══════════════════════════════════════════════════════════════════════════

def _summary_headline(summary: str | None) -> str:
    """The bold first line of a stored summary, without the ** markers."""
    if not summary:
        return ''
    return summary.strip().split('\n', 1)[0].strip().strip('*').strip()


async def _cluster_via_llm(
    emails: list[dict],
    notices: list[str],
) -> tuple[list[list[int]], list[str]]:
    """Cluster emails into topic groups using the LLM via OpenRouter.

    Returns (clusters, cluster_names) where clusters[i] is a list of email
    indices belonging to topic i, sorted by cluster size descending.
    If the LLM call fails, falls back to by-source grouping AND appends a
    user-visible notice (never silently — see daily log §20).
    """
    if not emails:
        return [], []

    # Build a compact list of emails for the prompt. The summary's headline
    # (Phase 1: summaries exist before grouping) says more than Gmail's preview.
    lines = []
    for i, e in enumerate(emails):
        gist = _summary_headline(e.get('summary')) or e['snippet'] or e['body'][:100]
        gist = gist.replace('\n', ' ')[:160]
        lines.append(f'[{i}] From: {sender_display(e["from"])} | Subject: {e["subject"]} | Gist: {gist}')

    email_block = '\n'.join(lines)

    prompt = f"""You are grouping newsletter emails into topic clusters for a news digest.

Emails ({len(emails)} total):
{email_block}

Group these emails into 2-8 topic clusters based on subject and content.
Each email must appear in exactly one cluster.
Return ONLY valid JSON — no markdown, no explanation:
{{
  "topics": [
    {{"label": "2-5 word title-case topic name", "email_ids": [0, 1, 2]}},
    ...
  ]
}}

Rules:
- Label should be a named entity, event, or clear theme (e.g. "OpenAI o3 Release", "AI Safety Research", "LLM Fine-tuning Techniques")
- Sort topics by number of emails descending
- If all emails are from different newsletters on different topics, prefer by-source grouping (use sender name as label)
- Never leave an email unassigned"""

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            data = await chat_completion(client, {
                'model': MODEL,
                'messages': [{'role': 'user', 'content': prompt}],
            })
            content = reply_text(data)

        match = re.search(r'\{[\s\S]*\}', content)
        raw = match.group(0) if match else '{}'
        data = json.loads(raw)

        clusters: list[list[int]] = []
        names: list[str] = []
        assigned: set[int] = set()

        for t in data.get('topics', []):
            label = t.get('label', 'General')
            ids   = [int(i) for i in t.get('email_ids', []) if 0 <= int(i) < len(emails)]
            if ids:
                clusters.append(ids)
                names.append(label)
                assigned.update(ids)

        if not assigned:
            # A reply with no usable topics (seen 2026-10-21) would otherwise put
            # every email in "Other Newsletters" silently; fall back with a notice.
            raise ValueError('no topics in the AI reply')

        # Any unassigned emails go into a catch-all cluster
        unassigned = [i for i in range(len(emails)) if i not in assigned]
        if unassigned:
            clusters.append(unassigned)
            names.append('Other Newsletters')

        # Sort by cluster size descending (LLM may not always sort correctly)
        paired = sorted(zip(clusters, names), key=lambda x: len(x[0]), reverse=True)
        if paired:
            clusters, names = zip(*paired)
            return list(clusters), list(names)
        return [], []

    except Exception as e:
        reason = describe_llm_error(e)
        print(f'[newsletter] topic clustering failed ({reason}); falling back to by-source for {len(emails)} emails')
        notices.append(f'Topic grouping failed ({reason}), so these emails are grouped by source instead.')
        return _group_by_source(emails)


async def _cluster_via_llm_batched(
    emails: list[dict],
    emit_event: Callable[[dict], Awaitable[None]] | None = None,
    notices: list[str] | None = None,
) -> tuple[list[list[int]], list[str]]:
    """Cluster emails into topic groups, splitting into CLUSTER_BATCH_SIZE-sized
    batches for large email counts instead of sending one giant prompt.

    An explicit "By topic" choice from the user is always honored — unlike the
    old AUTO_BY_SOURCE_THRESHOLD design (retired), which silently switched to
    by-source grouping above a fixed email count regardless of what the user
    asked for. Batching keeps every individual LLM prompt small (bounded by
    CLUSTER_BATCH_SIZE) no matter how large the total email count gets, so
    large Custom date ranges no longer need to fall back at all.

    Same-labeled clusters across batches are merged (case-insensitive,
    whitespace-normalized exact match) so the same topic doesn't fragment into
    several small per-batch clusters. This is a simple exact-match merge, not
    fuzzy/semantic matching — batches phrasing the same topic differently
    (e.g. "OpenAI GPT-5 Release" vs "OpenAI GPT-5 Launch") won't merge; a
    fuzzy/embedding-based merge pass is a possible future enhancement, not
    built here.
    """
    notices = notices if notices is not None else []
    if len(emails) <= CLUSTER_BATCH_SIZE:
        return await _cluster_via_llm(emails, notices)

    batches = [emails[i:i + CLUSTER_BATCH_SIZE] for i in range(0, len(emails), CLUSTER_BATCH_SIZE)]
    total_batches = len(batches)

    merged_clusters: list[list[int]] = []
    # label (normalized) -> index into merged_clusters, for exact-match merging
    label_index: dict[str, int] = {}
    merged_names: list[str] = []

    offset = 0
    for batch_num, batch in enumerate(batches, start=1):
        if emit_event:
            await emit_event({'type': 'searching', 'query': f'Clustering batch {batch_num}/{total_batches} ({len(batch)} emails)…'})

        batch_clusters, batch_names = await _cluster_via_llm(batch, notices)

        for ids, name in zip(batch_clusters, batch_names):
            global_ids = [offset + i for i in ids]
            norm = name.strip().lower()
            if norm in label_index:
                merged_clusters[label_index[norm]].extend(global_ids)
            else:
                label_index[norm] = len(merged_clusters)
                merged_clusters.append(global_ids)
                merged_names.append(name)

        offset += len(batch)

    # Sort by cluster size descending, same convention as the single-batch path
    paired = sorted(zip(merged_clusters, merged_names), key=lambda x: len(x[0]), reverse=True)
    if not paired:
        return [], []
    clusters, names = zip(*paired)
    return list(clusters), list(names)


# ═══════════════════════════════════════════════════════════════════════════
# LLM SUMMARIZATION (replaces Anthropic SDK calls)
# ═══════════════════════════════════════════════════════════════════════════

async def _summarize_via_openrouter(
    emails: list[dict],
    emit_event: Callable[[dict], Awaitable[None]] | None = None,
    notices: list[str] | None = None,
) -> dict[int, str]:
    """Generate a 2-4 sentence summary for each email via OpenRouter.

    Returns {email_index: summary_text}. A very short body (< 200 chars) is its
    own summary (no LLM call). Emails whose LLM call fails are left out, so the
    digest shows the Gmail snippet and the email isn't stored (retried next run).
    Processes up to 10 emails concurrently.
    Emits a progress event after each batch when there's more than one batch,
    so large digests (month range, many senders) show live progress instead
    of one static "Summarizing…" message for minutes.
    """
    if not OPENROUTER_API_KEY:
        return {}

    # URL-only / image-reference line pattern (mirrors gmail_tool.py)
    _url_line = re.compile(
        r'^(?:View image:\s*\(https?://[^)]+\)|https?://\S+|\[.*?\]\(https?://\S+\))$'
    )

    async def _summarize_one(idx: int, e: dict) -> tuple[int, str | None]:
        content = e['body'] or e['snippet']
        if len(content) < 200:
            return idx, e['snippet'] or content

        readable    = '\n'.join(ln for ln in content.split('\n') if not _url_line.match(ln.strip()))
        body_preview = readable[:3500]

        prompt = (
            'Summarize this newsletter/email with:\n'
            '1. A single bold headline sentence (the key takeaway)\n'
            '2. 3-4 bullet points with the most important specific details\n\n'
            'Format your response exactly like this:\n'
            '**[headline sentence here]**\n'
            '• [bullet point 1]\n'
            '• [bullet point 2]\n'
            '• [bullet point 3]\n\n'
            'Rules:\n'
            '- Be specific about what was reported or discussed\n'
            '- Do not start with "This article", "This email", or "This newsletter"\n'
            '- Each bullet must be a standalone fact or insight\n\n'
            f'Subject: {e["subject"]}\n'
            f'From: {sender_display(e["from"])}\n'
            f'Content:\n{body_preview}'
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                data = await chat_completion(client, {
                    'model': MODEL,
                    # Thinking counts against max_tokens. 2026-11-13: even minimal effort
                    # thought ~280 tokens on a summary, so 450 left too little room
                    # (finish_reason=length, content null → every summary failed).
                    'max_tokens': 1200,
                    'reasoning': {'effort': 'minimal'},
                    'messages': [{'role': 'user', 'content': prompt}],
                })
                return idx, reply_text(data)
        except Exception as exc:
            # Failed emails aren't stored, so they're retried next run.
            print(f'[newsletter] summary failed for email {idx} ({type(exc).__name__}: {exc})')
            failures.append(describe_llm_error(exc))
            return idx, None

    failures: list[str] = []
    results: dict[int, str] = {}
    batch_size = 10  # concurrent requests; Phase 0 (2026-10-20): was 5
    for i in range(0, len(emails), batch_size):
        batch = [(i + j, emails[i + j]) for j in range(min(batch_size, len(emails) - i))]
        batch_results = await asyncio.gather(*[_summarize_one(idx, e) for idx, e in batch])
        results.update((idx, s) for idx, s in batch_results if s)
        if emit_event and len(emails) > batch_size:
            await emit_event({'type': 'searching', 'query': f'Summarized {i + len(batch)}/{len(emails)} new emails…'})

    if failures and notices is not None:
        notices.append(
            f'Summaries are unavailable for {len(failures)} of {len(emails)} new emails ({failures[0]}); '
            "Gmail's preview text is shown instead."
        )
    return results


# ═══════════════════════════════════════════════════════════════════════════
# DIGEST ASSEMBLY
# ═══════════════════════════════════════════════════════════════════════════

def _build_newsletter_digest(
    emails: list[dict],
    clusters: list[list[int]],
    cluster_names: list[str],
    summaries: dict[int, str],
    time_range: str,
    tz_name: str = 'UTC',
    notices: list[str] | None = None,
) -> NewsDigest:
    """Convert clustered + summarized emails into a NewsDigest."""
    topics: list[TopicCluster] = []

    for name, cluster in zip(cluster_names, clusters):
        articles: list[ArticleItem] = []
        for idx in cluster:
            e = emails[idx]
            url     = pick_primary_link(e['links'])
            excerpt = summaries.get(idx) or e['snippet'] or ''

            # Deduplicate up to 5 links (tracking links already filtered by extract_urls).
            # Uses dedup_key(), not a blind query-string strip — some senders (e.g.
            # AlphaSignal) route every distinct article through an identical-path
            # redirector and only differ by query param, so stripping the whole
            # query would collapse genuinely different articles into one.
            seen_norms: set[str] = set()
            deduped_links: list[str] = []
            for link in e['links']:
                norm = dedup_key(link)
                if norm not in seen_norms:
                    seen_norms.add(norm)
                    deduped_links.append(link)
                if len(deduped_links) >= 5:
                    break

            articles.append(ArticleItem(
                message_id     = e['id'],
                title          = e['subject'],
                url            = url,
                source         = sender_display(e['from']),
                published_date = format_header_date(e['date'], tz_name),
                excerpt        = excerpt,
                links          = deduped_links,
            ))
        if articles:
            topics.append(TopicCluster(
                label         = name,
                article_count = len(articles),
                articles      = articles,
            ))

    return NewsDigest(
        mode         = 'newsletter',
        time_range   = time_range,
        region       = None,
        generated_at = now_iso(),
        topics       = topics,
        notices      = list(dict.fromkeys(notices or [])),  # de-duplicated, order kept
    )


# ═══════════════════════════════════════════════════════════════════════════
# HYBRID SUBJECT SEARCH (design 18)
# ═══════════════════════════════════════════════════════════════════════════

HYBRID_UNAVAILABLE_NOTICE = 'Related-by-meaning search is unavailable right now, so only word matches are shown.'


async def _hybrid_select(service, mailbox: Mailbox, start_iso: str, end_iso: str, senders: list[str], phrase: str):
    """Pick the emails for a hybrid search. Returns (ids, truncated, tiers, notices); tiers is
    None when the meaning search failed, and ids are then exactly Gmail's subject:(…) match,
    the same as with the toggle off (design 18 D8)."""
    # One thread, one after the other: the Gmail client (httplib2) is not thread-safe, and sharing it
    # across two threads broke the TLS stream ("bad record mac", read timeouts) on 2026-12-03.
    def list_both():
        return (list_message_ids(service, build_query(start_iso, end_iso, senders, '')),
                list_message_ids(service, build_query(start_iso, end_iso, senders, phrase)))

    (candidates, cand_truncated), (gmail_exact, exact_truncated) = await asyncio.to_thread(list_both)
    notices: list[str] = []
    if cand_truncated:
        notices.append(f'Related matches cover the newest {len(candidates)} emails in this range.')
    started = time.monotonic()
    phrase_vec = asyncio.create_task(embed_query(phrase))  # in parallel with indexing
    try:
        missing = await newsletter_index.missing_ids(mailbox, candidates)
        stored = await newsletter_store.load_emails(mailbox, missing, SUMMARY_VERSION)  # reuse, never summarize (D1)
        need_metadata = [i for i in missing if i not in stored]
        metadata = await asyncio.to_thread(fetch_metadata_by_id, service, need_metadata) if need_metadata else []
        indexed = await newsletter_index.index_emails(mailbox, [stored[i] for i in missing if i in stored] + metadata)
        corrected = await newsletter_index.correct_phrase(mailbox, candidates, phrase)
        query_vec = await embed_query(corrected) if corrected else await phrase_vec
        if corrected:
            phrase_vec.cancel()
        tiers = await newsletter_index.hybrid_tiers(mailbox, candidates, gmail_exact, phrase, corrected, query_vec)
    except Exception as e:
        phrase_vec.cancel()
        print(f'[newsletter-hybrid] meaning search failed ({type(e).__name__}: {e}); word matches only')
        return gmail_exact, exact_truncated, None, [HYBRID_UNAVAILABLE_NOTICE]
    # Decision D-11: the 2.0–2.5 band is logged (never the phrase or subjects) to decide later
    # whether to show it.
    print(f'[newsletter-hybrid] candidates={len(candidates)} indexed={indexed} exact={len(tiers.exact)} '
          f'related={len(tiers.related)} band={tiers.band_size} corrected={bool(tiers.corrected_phrase)} '
          f'ms={int((time.monotonic() - started) * 1000)}')
    return tiers.exact + tiers.related, exact_truncated, tiers, notices


def _below_cutoff_items(tiers: newsletter_index.Tiers, tz_name: str) -> list[BelowCutoffItem]:
    """Decision D-23: the band (2.0 ≤ z < 2.5) as review rows; subject, sender, date from the index only."""
    tz = resolve_tz(tz_name)
    return [
        BelowCutoffItem(
            message_id=b['message_id'], subject=b['subject'], sender=b['sender'],
            date=datetime.fromtimestamp(b['email_date'] / 1000, tz).strftime('%Y-%m-%d') if b.get('email_date') else None,
            meaning=round(b['meaning'], 3), z=round(b['z'], 2),
        )
        for b in tiers.band
    ]


# ═══════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════

async def run_gmail_digest(
    time_range: str,
    senders: list[str] | None,
    subject_kw: str | None,
    by_source: bool,
    emit_event: Callable[[dict], Awaitable[None]] | None,
    tz_name: str = 'UTC',
    start_date: str | None = None,
    end_date: str | None = None,
    requested_by: str | None = None,
    mailbox: Mailbox | None = None,
    hybrid: bool = False,
    understand_from: bool = False,
    catchup: str | None = 'background',
    show_below_cutoff: bool = False,
) -> NewsDigest | None:
    """Fetch, summarize and cluster Gmail newsletter emails into a NewsDigest.

    Every email in the range is included. Summaries are reused from
    newsletter_store, so only emails not seen before (or summarized under an
    older SUMMARY_VERSION) are fetched in full and summarized.

    Phase 2: when more than ingest.INLINE_SUMMARY_LIMIT emails need a summary
    and the caller is a signed-in user (`requested_by`), they are summarized by
    the background job instead: an 'ingest' event carries the job, and the
    function returns None (no digest yet; the UI re-runs when the job is done).

    Args:
        time_range:  'today' | 'yesterday' | 'week' | 'month' | 'custom'
        senders:     Optional list of sender email addresses to filter by.
        subject_kw:  Optional keyword to filter by subject line.
        by_source:   If True, group emails by sender instead of LLM topic clusters.
        emit_event:  Async callback for streaming search-progress events to the UI.
        tz_name:     IANA timezone name (e.g. 'America/Los_Angeles') used to resolve
                     'today'/'yesterday' day boundaries to the user's local calendar day.
        start_date:  'YYYY-MM-DD' — only used when time_range == 'custom'.
        end_date:    'YYYY-MM-DD' — only used when time_range == 'custom'; defaults
                     to start_date (single-day digest) when omitted.
        requested_by: User id charged for a background job; None (e.g. MCP
                     callers) always summarizes inline.
        mailbox:     The requesting user's connected mailbox (services/mailboxes.py).
        hybrid:      Design 18: with a subject phrase, also find emails by stemmed words,
                     corrected typos and meaning, in two groups. False (and always for MCP)
                     = exactly Gmail's subject:(…) word match, as before.
        understand_from: Decision D-19: a phrase starting "from <sender>" (optionally
                     "… about <topic>") searches that sender by name or address instead of
                     the senders list, with the rest as the topic. Ignored when `senders`
                     ("From addresses") is given. False for MCP callers.
        catchup:     Decision D-20, when more than ingest.INLINE_SUMMARY_LIMIT emails need a
                     summary for a signed-in user: 'ask' → emit 'catchup_required' and return
                     None (the UI asks); 'background' (default, and what older clients get)
                     → the background job; 'newest' →
                     summarize the newest INLINE_SUMMARY_LIMIT now, show the rest with Gmail's
                     preview. Searches of senders outside the list ("from …" or "From
                     addresses") always use 'newest'.
        show_below_cutoff: Decision D-23 (owner only, set by the caller from the signed-in role):
                     list the emails just below the meaning cut-off (2.0 ≤ z < 2.5) for review.

    Returns:
        NewsDigest with mode='newsletter', topics populated from email clusters,
        or None when the summarizing was handed to the background job.
    """
    dates      = resolve_date_range(time_range, tz_name, start_date, end_date)
    start_iso  = dates['start']
    end_iso    = dates['end']

    empty_digest = NewsDigest(
        mode='newsletter',
        time_range=time_range,
        region=None,
        generated_at=now_iso(),
        topics=[],
    )

    # ── Step 1: Auth ────────────────────────────────────────────────────────
    if emit_event:
        await emit_event({'type': 'searching', 'query': 'Connecting to Gmail…'})

    try:
        if mailbox is None:
            raise MailboxError('not_connected', 'Connect your Gmail first.', 409)
        service = await mailboxes.gmail_service(mailbox)
    except Exception as e:
        if emit_event:
            await emit_event({'type': 'error', 'message': describe_gmail_error(e)})
        return empty_digest

    # ── Step 2: Senders: "From addresses", else a sender named in the phrase (D-19), else the list ──
    effective_senders = senders or []
    sender_phrase = parse_sender_phrase(subject_kw or '') if understand_from and not effective_senders else None
    if sender_phrase:
        effective_senders = [sender_phrase.gmail_term]
        subject_kw = sender_phrase.topic
    if not effective_senders:
        try:
            sources = await load_sources(mailbox.user_id)
            effective_senders = sources.get('newsletters', [])
            if not effective_senders:
                if emit_event:
                    await emit_event({'type': 'error', 'message': 'No newsletter senders configured. Add sender domains via Manage Sources in the Newsletter panel.'})
                return empty_digest
        except Exception:
            if emit_event:
                await emit_event({'type': 'error', 'message': 'Could not load newsletter senders from database. Add senders in Manage Sources or check your database connection.'})
            return empty_digest

    # ── Step 3: List the emails in the range ─────────────────────────────────
    date_label = format_range_label(start_iso, end_iso)
    phrase = (subject_kw or '').strip()
    tiers: newsletter_index.Tiers | None = None
    notices: list[str] = []
    search_notes: list[str] = []  # D-21: what was searched; shown as a plain line, not a warning
    if understand_from and phrase:
        cleaned = clean_topic(phrase)
        if cleaned != ' '.join(phrase.split()):
            if not sender_phrase:  # a sender search already shows its topic
                search_notes.append(f'Searching for: {cleaned}' if cleaned else 'Searching for: all emails (no topic words left)')
            phrase = cleaned

    if hybrid and phrase:
        if emit_event:
            await emit_event({'type': 'searching', 'query': f'Gmail {date_label} (words + meaning)'})
        ids, truncated, tiers, notices = await _hybrid_select(
            service, mailbox, start_iso, end_iso, effective_senders, phrase,
        )
    else:
        query = build_query(start_iso, end_iso, effective_senders, phrase)
        if emit_event:
            await emit_event({'type': 'searching', 'query': f'Gmail {date_label}'})
        ids, truncated = await asyncio.to_thread(list_message_ids, service, query)
    if tiers is not None and tiers.corrected_phrase:
        search_notes.append(f'Showing results for "{tiers.corrected_phrase}".')
    # D-24: no subject has every word ("AI news") → the subjects with the most of the words, said in a note.
    if understand_from and phrase and not (tiers.exact if tiers is not None else ids):
        most_ids, used = await asyncio.to_thread(
            most_words_match, service, build_query(start_iso, end_iso, effective_senders, ''), phrase)
        if most_ids:
            if tiers is not None:
                taken = set(most_ids)
                tiers.exact = most_ids
                tiers.related = [i for i in tiers.related if i not in taken]
                ids = most_ids + tiers.related
            else:
                ids = most_ids
            shown = ' or '.join(f'“{w}”' for w in used)
            search_notes.append(f'No subject has all of “{phrase}”; showing subjects with {shown}.')
    below_cutoff = _below_cutoff_items(tiers, tz_name) if show_below_cutoff and tiers is not None else []
    # D-25: a name said without "from" ("Vanguard emails") matched no subject words (only related-by-meaning
    # emails, or nothing); count that sender in the range and offer "from <name>".
    hint = None
    if understand_from and phrase and not sender_phrase and not senders \
            and not (tiers.exact if tiers is not None else ids):
        try:
            hint = await asyncio.to_thread(sender_hint, service, start_iso, end_iso, phrase)
        except Exception as e:
            print(f'[newsletter] sender hint skipped ({type(e).__name__}: {e})')
    search_version = 2 if tiers is not None else 1
    searched = {
        'search_sender': sender_phrase.label if sender_phrase else None,
        'search_topic': (phrase or None) if sender_phrase else None,
    }

    if emit_event:
        n = len(ids)
        await emit_event({
            'type':      'results',
            'count':     n,
            'truncated': truncated,
            'query':     f'Gmail (first {n} emails — more matched)' if truncated
                         else f'Gmail ({n} email{"s" if n != 1 else ""})',
        })

    if not ids:
        # Lets the UI say "no emails from your N senders in this range".
        suggestion = None
        if sender_phrase:  # nobody by that name in range: offer the closest stored From name (D-19)
            try:
                suggestion = await suggest_sender(mailbox, sender_phrase)
            except Exception as e:
                print(f'[newsletter] sender suggestion skipped ({type(e).__name__}: {e})')
            if suggestion and suggestion['name'].lower() == sender_phrase.label:
                suggestion = None  # same sender, just nothing in this date range
        return empty_digest.model_copy(update={
            'sender_count': len(effective_senders), 'search_version': search_version, 'notices': notices,
            'search_notes': search_notes, 'below_cutoff': below_cutoff, 'sender_suggestion': suggestion,
            'sender_hint': hint, **searched,
        })

    if truncated:
        notices.append(f'Only the first {len(ids)} matching emails are included (the per-run limit). Narrow the date range or sender filter to see the rest.')

    # ── Step 4: Reuse stored summaries; fetch only new emails (Phase 1) ─────
    # Every email in the range is included (the digested label never filters);
    # only emails without a current stored summary are fetched and summarized.
    store_ok = True
    try:
        stored = await newsletter_store.load_emails(mailbox, ids, SUMMARY_VERSION)
    except Exception as e:
        print(f'[newsletter] summary store unavailable ({type(e).__name__}: {e}); summarizing every email')
        stored, store_ok = {}, False
        notices.append('Stored summaries could not be read, so every email was summarized again.')

    new_ids = [i for i in ids if i not in stored]

    # ── Step 4b: Too many to summarize within the request (decision D-20) ───
    preview_ids: list[str] = []  # 'newest': shown with Gmail's preview instead of a summary
    limit = ingest.INLINE_SUMMARY_LIMIT
    outside_senders = sender_phrase is not None or bool(senders)
    choice = 'inline'
    if requested_by and store_ok and len(new_ids) > limit:
        choice = 'newest' if outside_senders else (catchup if catchup in ('ask', 'background', 'newest') else 'background')
    if choice == 'ask':  # the panel asks first
        if emit_event:
            per_summary = await ingest.cost_per_summary(requested_by)
            await emit_event({
                'type':          'catchup_required',
                'new_count':     len(new_ids),
                'stored_count':  len(stored),
                'estimate_usd':  round(len(new_ids) * per_summary, 2),
                'inline_limit':  limit,
            })
        return None
    if choice == 'newest':
        preview_ids, new_ids = new_ids[limit:], new_ids[:limit]
        notices.append(
            f'{len(preview_ids)} older emails from senders outside your list show Gmail\'s preview instead of a summary '
            f'(those searches summarize at most {limit} at a time).'
            if outside_senders else
            f'Only the newest {limit} new emails were summarized; {len(preview_ids)} older ones show Gmail\'s preview. '
            'Run again and choose "Summarize all" to summarize them.'
        )
    if choice == 'background':
        try:
            job = await ingest.request_job(mailbox, new_ids, requested_by, tz_name)
        except Exception as e:
            print(f'[newsletter] could not queue a background job ({type(e).__name__}: {e}); summarizing inline')
        else:
            if emit_event:
                await emit_event({
                    'type':   'ingest',
                    'job_id': job['id'],
                    'status': job['status'],
                    'total':  job['total'],
                    'done':   job['done_count'],
                    'query':  f'Summarizing {len(new_ids)} new emails in the background ({len(stored)} already summarized)…',
                })
            return None

    fetched = await asyncio.to_thread(fetch_emails_by_id, service, new_ids) if new_ids else []
    fetched_by_id = {e['id']: e for e in fetched}
    if preview_ids:  # metadata only; never summarized here
        for e in await asyncio.to_thread(fetch_metadata_by_id, service, preview_ids):
            fetched_by_id[e['id']] = {**e, 'links': [], 'body': '', 'summary': None}
    emails = [stored.get(i) or fetched_by_id.get(i) for i in ids]  # Gmail's order (newest first)
    emails = [e for e in emails if e is not None]
    if not emails:
        return empty_digest

    # ── Step 5: Tag matched emails with [gmail-ai-digested] (marker only) ───
    try:
        label_id = await asyncio.to_thread(ensure_label, service, DIGESTED_LABEL)
        await asyncio.to_thread(add_label, service, [e['id'] for e in emails], label_id)
    except Exception:
        pass  # tagging failure is non-fatal

    # ── Step 6: Summarize new emails, store them ────────────────────────────
    if emit_event:
        reused = len(emails) - len(fetched)
        await emit_event({'type': 'searching', 'query': f'Summarizing {len(fetched)} new emails ({reused} already summarized)…'})

    new_summaries = await _summarize_via_openrouter(fetched, emit_event, notices)
    for idx, e in enumerate(fetched):
        e['summary'] = new_summaries.get(idx)
    if store_ok:
        try:
            await newsletter_store.save_emails(mailbox, fetched, SUMMARY_VERSION)
            await newsletter_store.purge_expired()
        except Exception as e:
            print(f'[newsletter] could not store summaries ({type(e).__name__}: {e}); they will be redone next run')
    if tiers is not None:
        try:  # best effort: a missing summary vector only weakens the next meaning search
            await newsletter_index.add_summary_vectors(mailbox, fetched)
        except Exception as e:
            print(f'[newsletter-hybrid] summary vectors skipped ({type(e).__name__}: {e})')

    # ── Step 7: Cluster (after summarizing, so grouping sees the headlines) ─
    # The user's explicit by_source choice is always honored — large email
    # counts no longer force a silent fallback to by-source grouping (that
    # AUTO_BY_SOURCE_THRESHOLD design has been retired). Large "by topic"
    # requests are instead handled by batching the LLM clustering call — see
    # _cluster_via_llm_batched, which emits its own per-batch progress events.
    if emit_event:
        mode_label = 'by source' if by_source else 'by topic'
        await emit_event({'type': 'searching', 'query': f'Clustering {len(emails)} emails {mode_label}…'})

    if by_source:
        clusters, cluster_names = _group_by_source(emails)
    else:
        clusters, cluster_names = await _cluster_via_llm_batched(emails, emit_event, notices)

    # ── Step 8: Assemble digest ──────────────────────────────────────────────
    summaries = {idx: e['summary'] for idx, e in enumerate(emails) if e.get('summary')}
    digest = _build_newsletter_digest(emails, clusters, cluster_names, summaries, time_range, tz_name, notices)
    if tiers is not None:
        related = set(tiers.related)
        for topic in digest.topics:
            for a in topic.articles:
                a.match_tier = 'related' if a.message_id in related else 'exact'
                a.match_score = tiers.scores.get(a.message_id or '')
    digest.search_version = search_version
    digest.search_notes = search_notes
    digest.below_cutoff = below_cutoff
    digest.sender_hint = hint
    if sender_phrase:
        digest.search_sender, digest.search_topic = searched['search_sender'], searched['search_topic']
        digest.matched_senders = list(dict.fromkeys(e['from'] for e in emails if e.get('from')))[:5]
    return digest

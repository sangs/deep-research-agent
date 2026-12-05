from pydantic import BaseModel
from typing import Literal, Optional


class ArticleItem(BaseModel):
    title: str
    url: str
    source: str           # domain extracted from URL
    published_date: Optional[str] = None
    excerpt: str          # first 300 chars of text
    links: list[str] = []  # additional URLs from the email (newsletter only)
    message_id: Optional[str] = None  # Gmail message id (newsletter only) — used by organize actions
    # Newsletter hybrid search (design 18): which group the email is in, and its meaning score.
    match_tier: Optional[Literal['exact', 'related']] = None
    match_score: Optional[float] = None


class TopicCluster(BaseModel):
    label: str            # 2-6 words, title case, no verbs
    article_count: int
    articles: list[ArticleItem]


class BelowCutoffItem(BaseModel):
    """Decision D-23: an email scoring 2.0 ≤ z < 2.5 (not shown as a match), listed for the owner's review."""
    message_id: str
    subject: str
    sender: str
    date: Optional[str] = None  # YYYY-MM-DD in the reader's timezone
    meaning: float
    z: float


class NewsDigest(BaseModel):
    mode: str
    time_range: str
    region: Optional[str] = None
    generated_at: str     # ISO timestamp
    topics: list[TopicCluster]
    notices: list[str] = []  # user-visible warnings, e.g. topic grouping fell back to by-source
    search_notes: list[str] = []  # not warnings: what was searched, e.g. "Searching for: AI" (D-21)
    sender_count: Optional[int] = None  # newsletter: senders searched (set when no emails matched)
    # 1 (or missing) = Gmail word match only; 2 = hybrid groups (design 18 §6). Never part of the cache key.
    search_version: int = 1
    # "from <sender> about <topic>" (decision D-19): how the phrase was understood, who matched,
    # and, when nobody matched, the closest stored sender {name, address}.
    search_sender: Optional[str] = None
    search_topic: Optional[str] = None
    matched_senders: list[str] = []
    sender_suggestion: Optional[dict] = None
    # D-25: topic found nothing but a sender is named like it: {phrase: 'from X', name, count, more}
    sender_hint: Optional[dict] = None
    below_cutoff: list[BelowCutoffItem] = []  # D-23: owner only; empty for everyone else

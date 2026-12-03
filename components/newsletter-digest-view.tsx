'use client';

import { useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { ExternalLink, ChevronDown, AlertTriangle, FolderInput } from 'lucide-react';
import { FolderDialog, ORGANIZE_PREFIX, SelectionBar, TopicSelectCheckbox, topicFolderName, useGmailOrganize } from '@/components/gmail-organize';
import { renderExcerpt } from '@/components/news-card';
import { formatBareDate } from '@/lib/date-utils';
import { labelLinks } from '@/lib/link-utils';
import type { TopicCluster } from '@/components/topic-group';
import type { BelowCutoffItem } from '@/components/news-dashboard';
import type { ArticleItem } from '@/components/news-card';

interface OpenArticle {
  article: ArticleItem;
}

interface NewsletterDigestViewProps {
  topics: TopicCluster[];
  /** Backend warnings for this digest: per-run email limit reached, topic grouping
   *  fell back to by-source, summaries unavailable. Never silently degraded. */
  notices?: string[];
  /** Element id prefix for the section anchors; must differ when two views share a page. */
  sectionIdPrefix?: string;
}

// Articles shown per topic group before a "Show more" expander appears —
// bounds initial DOM size regardless of how large the digest is.
const VISIBLE_STEP = 10;

export function NewsletterDigestView({ topics, notices = [], sectionIdPrefix = 'nl-section' }: NewsletterDigestViewProps) {
  const [openArticle, setOpenArticle] = useState<OpenArticle | null>(null);
  const [visibleCounts, setVisibleCounts] = useState<Record<number, number>>({});
  const org = useGmailOrganize();
  const canOrganize = !!org?.available;
  const [moveTopic, setMoveTopic] = useState<{ label: string; ids: string[] } | null>(null);

  // Build flat index: each article gets a sequential number across all groups
  let counter = 0;
  const groupsWithNumbers = topics.map((cluster, groupIdx) => ({
    cluster,
    groupIdx,
    articles: cluster.articles.map((article) => ({ article, num: ++counter })),
  }));

  const totalArticles = counter;

  function showMore(groupIdx: number) {
    setVisibleCounts((prev) => ({ ...prev, [groupIdx]: (prev[groupIdx] ?? VISIBLE_STEP) + VISIBLE_STEP }));
  }

  function scrollToSection(groupIdx: number) {
    const el = document.getElementById(`${sectionIdPrefix}-${groupIdx}`);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  const chip = 'bg-accent/10 text-accent border-accent/20';

  return (
    <div className="space-y-8">
      {/* Backend notices (limit reached, by-source fallback, missing summaries) */}
      {notices.length > 0 && (
        <div role="status" className="space-y-1 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
          {notices.map((n) => (
            <p key={n} className="flex items-start gap-2">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
              <span>{n}</span>
            </p>
          ))}
        </div>
      )}

      {/* AT A GLANCE */}
      <div className="rounded-xl border border-border/60 bg-muted/30 px-5 py-4 space-y-3">
        <p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">
          At a Glance
        </p>
        <ul className="space-y-1.5">
          {topics.map((cluster, i) => (
            <li key={i}>
              <button
                onClick={() => scrollToSection(i)}
                className="flex items-center gap-2 text-sm text-foreground/80 hover:text-foreground transition-colors group text-left"
              >
                <span className="text-muted-foreground/50 group-hover:text-primary transition-colors">·</span>
                <span className="group-hover:text-primary transition-colors">{cluster.label}</span>
                <Badge
                  variant="outline"
                  className="text-[9px] px-1 py-0 h-4 border-border/60 text-muted-foreground"
                >
                  {cluster.articles.length}
                </Badge>
              </button>
            </li>
          ))}
        </ul>
        <p className="text-[10px] text-muted-foreground/60 pt-1">
          {totalArticles} articles across {topics.length} topics
        </p>
      </div>

      {/* MY NEWSLETTERS */}
      <div className="space-y-8">
        <p className="text-[10px] font-bold uppercase tracking-widest text-muted-foreground">
          My Newsletters
        </p>

        {groupsWithNumbers.map(({ cluster, groupIdx, articles }) => (
          <div key={groupIdx} id={`${sectionIdPrefix}-${groupIdx}`} className="space-y-1">
            {/* Section heading */}
            <div className="flex items-center gap-3 mb-3">
              {canOrganize && (
                <TopicSelectCheckbox
                  topic={cluster.label}
                  ids={cluster.articles.map((a) => a.message_id).filter((id): id is string => !!id)}
                />
              )}
              <span className="text-xs font-semibold text-foreground/70 uppercase tracking-wide">
                {cluster.label}
              </span>
              <div className="h-px flex-1 bg-border/60" />
              {canOrganize && (() => {
                const ids = cluster.articles.map((a) => a.message_id).filter((id): id is string => !!id);
                return ids.length > 0 ? (
                  <button
                    type="button"
                    onClick={() => setMoveTopic({ label: cluster.label, ids })}
                    className="flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground transition-colors"
                    title={`Move all ${ids.length} emails in this topic to a folder`}
                  >
                    <FolderInput className="h-3 w-3" /> Move all {ids.length}…
                  </button>
                ) : null;
              })()}
            </div>

            {/* Article rows — paginated so a huge digest doesn't dump its entire
                article list into the DOM at once */}
            {articles.slice(0, visibleCounts[groupIdx] ?? VISIBLE_STEP).map(({ article, num }) => {
              const date = formatBareDate(article.published_date);
              return (
                <div
                  key={num}
                  className="flex items-start gap-3 py-2 px-2 rounded-lg hover:bg-muted/40 cursor-pointer transition-colors group"
                  onClick={() => setOpenArticle({ article })}
                >
                  {/* Select for bulk actions (owner only, when the email id is known) */}
                  {canOrganize && article.message_id && (
                    <input
                      type="checkbox"
                      className="mt-1 shrink-0"
                      aria-label={`Select "${article.title}"`}
                      checked={org!.selected.has(article.message_id)}
                      onChange={() => org!.toggle(article.message_id!)}
                      onClick={(e) => e.stopPropagation()}
                    />
                  )}
                  {/* Number */}
                  <span className="text-[11px] font-bold text-primary/70 tabular-nums w-5 shrink-0 mt-0.5">
                    {String(num).padStart(2, '0')}
                  </span>

                  {/* Title */}
                  <div className="flex-1 min-w-0">
                    {article.url ? (
                      <a
                        href={article.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-sm font-medium leading-snug hover:text-primary transition-colors line-clamp-2"
                        onClick={(e) => e.stopPropagation()}
                      >
                        {article.title}
                      </a>
                    ) : (
                      <span className="text-sm font-medium leading-snug line-clamp-2">
                        {article.title}
                      </span>
                    )}
                  </div>

                  {/* Source + date */}
                  <div className="flex items-center gap-1.5 shrink-0 mt-0.5">
                    <Badge className={`text-[10px] font-medium border px-1.5 py-0 h-4 ${chip}`}>
                      {article.source}
                    </Badge>
                    {date && (
                      <span className="text-[10px] text-muted-foreground tabular-nums hidden sm:block">
                        {date}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}

            {/* Show more — reveals the next VISIBLE_STEP articles in this group */}
            {articles.length > (visibleCounts[groupIdx] ?? VISIBLE_STEP) && (
              <button
                onClick={() => showMore(groupIdx)}
                className="flex items-center gap-1 pl-2 pt-1 text-xs text-muted-foreground hover:text-primary transition-colors"
              >
                <ChevronDown className="h-3 w-3" />
                Show {Math.min(VISIBLE_STEP, articles.length - (visibleCounts[groupIdx] ?? VISIBLE_STEP))} more
              </button>
            )}
          </div>
        ))}
      </div>

      <SelectionBar />
      {moveTopic && (
        <FolderDialog
          open
          mode="move"
          messageIds={moveTopic.ids}
          defaultName={topicFolderName(ORGANIZE_PREFIX, moveTopic.label)}
          onClose={() => setMoveTopic(null)}
        />
      )}

      {/* Sheet drawer */}
      <Sheet open={openArticle !== null} onOpenChange={(open) => !open && setOpenArticle(null)}>
        <SheetContent className="w-[420px] sm:w-[540px] overflow-y-auto">
          {openArticle && (
            <>
              <SheetHeader className="mb-4">
                <SheetTitle className="text-base leading-snug pr-4">
                  {openArticle.article.title}
                </SheetTitle>
                <div className="flex items-center gap-1.5 flex-wrap">
                  <Badge className={`text-[10px] font-medium border px-1.5 py-0 h-4 ${chip}`}>
                    {openArticle.article.source}
                  </Badge>
                  {formatBareDate(openArticle.article.published_date) && (
                    <span className="text-[10px] text-muted-foreground tabular-nums">
                      {formatBareDate(openArticle.article.published_date)}
                    </span>
                  )}
                </div>
              </SheetHeader>

              <div className="space-y-5">
                <div>{renderExcerpt(openArticle.article.excerpt)}</div>

                {(openArticle.article.links?.length ?? 0) > 0 && (
                  <div className="space-y-2">
                    <p className="text-[10px] font-semibold uppercase tracking-widest text-muted-foreground">
                      Links
                    </p>
                    <ul className="space-y-1.5">
                      {labelLinks(openArticle.article.links!).map(({ url, label }, i) => (
                        <li key={i}>
                          <a
                            href={url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="flex items-center gap-1.5 text-xs text-primary hover:underline"
                          >
                            <ExternalLink className="h-3 w-3 shrink-0" />
                            <span className="truncate">{label}</span>
                          </a>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}

// ── Hybrid subject search (design 18): two groups ─────────────────────────────

/** True when the digest came from a hybrid search (articles carry a match tier). */
export function hasMatchTiers(topics: TopicCluster[]): boolean {
  return topics.some((t) => t.articles.some((a) => a.match_tier));
}

function topicsInTier(topics: TopicCluster[], tier: 'exact' | 'related'): TopicCluster[] {
  return topics
    .map((t) => {
      const articles = t.articles.filter((a) => (a.match_tier ?? 'exact') === tier);
      return { ...t, articles, article_count: articles.length };
    })
    .filter((t) => t.articles.length > 0);
}

/** "Matches your words" then "Related by meaning"; each keeps its own topic groups. */
export function NewsletterTieredDigestView({ topics, notices = [] }: { topics: TopicCluster[]; notices?: string[] }) {
  const exact = topicsInTier(topics, 'exact');
  const related = topicsInTier(topics, 'related');
  const count = (ts: TopicCluster[]) => ts.reduce((n, t) => n + t.articles.length, 0);
  return (
    <div className="space-y-10">
      <section aria-labelledby="nl-tier-exact" className="space-y-3">
        <h3 id="nl-tier-exact" className="text-sm font-semibold">
          Matches your words <span className="font-normal text-muted-foreground">({count(exact)})</span>
        </h3>
        {exact.length > 0 ? (
          <NewsletterDigestView topics={exact} notices={notices} sectionIdPrefix="nl-exact" />
        ) : (
          <p className="text-xs text-muted-foreground">No subject in this range has all of your words.</p>
        )}
      </section>
      {related.length > 0 && (
        <section aria-labelledby="nl-tier-related" className="space-y-3 border-t pt-6">
          <h3 id="nl-tier-related" className="text-sm font-semibold">
            Related by meaning <span className="font-normal text-muted-foreground">({count(related)})</span>
          </h3>
          <p className="text-xs text-muted-foreground">
            These subjects use other words, but the email is about your topic.
          </p>
          {/* Notices go with the first group shown. */}
          <NewsletterDigestView topics={related} notices={exact.length > 0 ? [] : notices} sectionIdPrefix="nl-related" />
        </section>
      )}
    </div>
  );
}

/** Decision D-23 (owner only; the backend sends the list only to the owner): emails that scored just
 *  below the "related by meaning" cut-off (2.0 ≤ z < 2.5). Not matches and not summarized; listed
 *  so the owner can judge whether the cut-off hides real matches (decision D-11). */
export function BelowCutoffList({ items }: { items: BelowCutoffItem[] }) {
  if (items.length === 0) return null;
  return (
    <details className="mt-8 rounded-lg border border-dashed px-3 py-2 text-xs">
      <summary className="cursor-pointer select-none text-muted-foreground">
        Below the cut-off ({items.length}) — for review, not shown as matches
      </summary>
      <p className="mt-2 text-muted-foreground">
        These scored just under the &ldquo;related by meaning&rdquo; cut-off (z 2.0–2.5). Only you see this list; nothing here was summarized.
      </p>
      <ul className="mt-2 divide-y">
        {items.map((it) => (
          <li key={it.message_id} className="flex items-baseline gap-3 py-1.5">
            <span className="min-w-0 flex-1 truncate" title={it.subject}>{it.subject}</span>
            <span className="hidden max-w-[30%] truncate text-muted-foreground sm:inline" title={it.sender}>{it.sender.replace(/\s*<[^>]*>$/, '')}</span>
            {it.date && <span className="shrink-0 tabular-nums text-muted-foreground">{formatBareDate(it.date)}</span>}
            <span className="shrink-0 tabular-nums text-muted-foreground" title={`meaning score ${it.meaning}`}>z {it.z.toFixed(2)}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

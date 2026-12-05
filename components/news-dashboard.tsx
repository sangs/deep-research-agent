import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { NewsPanel } from '@/components/news-panel';
import { formatIsoDateTime } from '@/lib/date-utils';
import type { TopicCluster } from '@/components/topic-group';

export interface BelowCutoffItem {
  message_id: string;
  subject: string;
  sender: string;
  date: string | null;
  meaning: number;
  z: number;
}

export interface NewsDigest {
  mode: string;
  time_range: string;
  region: string | null;
  generated_at: string;
  topics: TopicCluster[];
  /** User-visible warnings from the backend (e.g. topic grouping fell back to by-source, per-run limit hit). */
  notices?: string[];
  /** Newsletter: not warnings; what was searched, e.g. "Searching for: AI" (decision D-21). */
  search_notes?: string[];
  /** Newsletter, owner only (decision D-23): emails just below the meaning cut-off, for review. */
  below_cutoff?: BelowCutoffItem[];
  /** Newsletter: how many senders were searched (set when no emails matched). */
  sender_count?: number | null;
  /** Newsletter: 1 (or missing) = Gmail word match only; 2 = hybrid groups (design 18 §6). Not in the cache key. */
  search_version?: number;
  /** "from <sender> about <topic>" (decision D-19): how the phrase was understood. */
  search_sender?: string | null;
  search_topic?: string | null;
  /** Up to 5 From lines that matched, e.g. "Mercer County Library <noreply@libraryaware.com>". */
  matched_senders?: string[];
  /** Nobody matched: the closest From name already stored for this mailbox. */
  sender_suggestion?: { name: string; address: string } | null;
  /** Topic found nothing, but emails in range came from a sender named like it (decision D-25). */
  sender_hint?: { phrase: string; name: string; count: number; more: boolean } | null;
}

interface NewsDashboardProps {
  digest: NewsDigest;
}

function getTabLabel(digest: NewsDigest): string {
  if (digest.mode === 'region' && digest.region) return `Region: ${digest.region}`;
  if (digest.mode === 'curated') return 'Curated Sources';
  return 'Global News';
}

function getModeType(mode: string): 'general' | 'curated' | 'region' {
  if (mode === 'curated') return 'curated';
  if (mode === 'region') return 'region';
  return 'general';
}

export function NewsDashboard({ digest }: NewsDashboardProps) {
  const tabLabel = getTabLabel(digest);
  const modeType = getModeType(digest.mode);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">
          {digest.topics.reduce((sum, t) => sum + t.article_count, 0)} articles across{' '}
          {digest.topics.length} topics · Generated {formatIsoDateTime(digest.generated_at)}
        </p>
      </div>

      <Tabs defaultValue="main">
        <TabsList>
          <TabsTrigger value="main">{tabLabel}</TabsTrigger>
        </TabsList>
        <TabsContent value="main" className="mt-4">
          <NewsPanel key={digest.generated_at} topics={digest.topics} mode={modeType} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

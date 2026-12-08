'use client';

import { useRef, useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { NewsDashboard, type NewsDigest } from '@/components/news-dashboard';
import { Search, FileText, AlertCircle } from 'lucide-react';
import { getBrowserTimezone } from '@/lib/date-utils';
import { blockedRunMessage, notifyUsageChanged } from '@/lib/usage-client';

type NewsStreamEvent =
  | { type: 'searching'; query: string }
  | { type: 'results'; count: number; total?: number; query: string }
  | { type: 'digest'; mode: string; time_range: string; region: string | null; generated_at: string; topics: NewsDigest['topics'] }
  | { type: 'ingest'; job_id: string; status: string; total: number; done: number; query: string }
  | { type: 'catchup_required'; new_count: number; stored_count: number; estimate_usd: number; inline_limit: number }
  | { type: 'done' }
  | { type: 'error'; message: string };

type Status = 'idle' | 'loading' | 'done' | 'error';

/** Newsletter scale-out Phase 2: a run with many unsummarized emails hands them
 *  to the backend's background job (backend/services/ingest.py). The hook polls
 *  the job and re-runs the same request when it finishes. */
export type IngestProgress = {
  jobId: string;
  status: string; // 'queued' | 'running' | 'done' | 'failed' | 'capped' | 'cancelled' | 'paused' (D-26)
  total: number;
  done: number;
  failed: number;
  error: string | null;
  /** Running spend of the job (D-20); missing until the first poll. */
  costUsd?: number;
};

/** A search needs more new summaries than are made while you wait (decision D-20): the panel
 *  asks before anything is spent. */
export type CatchupQuestion = { newCount: number; storedCount: number; estimateUsd: number; inlineLimit: number };
export type CatchupChoice = 'background' | 'newest';

type NewsRequest = {
  question?: string;
  mode: string;
  time_range: string;
  region?: string | null;
  // newsletter-specific (ignored by other modes)
  newsletter_senders?: string;
  newsletter_subject_kw?: string;
  newsletter_by_source?: boolean;
  newsletter_hybrid?: boolean;
  /** D-20: 'ask' = this client can show the catch-up question; missing = start the job as before. */
  newsletter_catchup?: 'ask' | CatchupChoice;
  // custom date range — only used when time_range === 'custom'
  start_date?: string;
  end_date?: string;
};
type RunOpts = { replaceThread?: boolean; retriedRateLimit?: boolean };

/** Ask the backend to stop a background job; the poll then sees 'cancelled'. Best effort. */
function cancelIngestJob(jobId: string): Promise<void> {
  return fetch(`/api/newsletter/jobs/${jobId}/cancel`, { method: 'POST' }).then(() => undefined, () => undefined);
}

const INGEST_POLL_MS = 5000;
const INGEST_MAX_WAIT_MS = 75 * 60 * 1000; // the job's own timeout is 60 min
const INGEST_MAX_RESUMES = 3; // re-runs after jobs, per click (each one shrinks the unsummarized set)

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const t = setTimeout(resolve, ms);
    signal.addEventListener('abort', () => { clearTimeout(t); resolve(); }, { once: true });
  });
}

/** Polls GET /api/newsletter/jobs/:id until the job ends, reporting progress.
 *  Returns null when aborted (the user pressed Stop). */
async function waitForIngestJob(
  jobId: string,
  signal: AbortSignal,
  onProgress: (p: IngestProgress) => void,
): Promise<IngestProgress | null> {
  const deadline = Date.now() + INGEST_MAX_WAIT_MS;
  while (!signal.aborted) {
    try {
      const res = await fetch(`/api/newsletter/jobs/${jobId}`, { signal });
      if (res.ok) {
        const p = { jobId, ...(await res.json()) } as IngestProgress;
        onProgress(p);
        if (!['queued', 'running'].includes(p.status)) return p;
      }
    } catch {
      if (signal.aborted) return null;
      // transient network error: keep polling
    }
    if (Date.now() > deadline) {
      return { jobId, status: 'failed', total: 0, done: 0, failed: 0, error: 'the background job took longer than 75 minutes' };
    }
    await sleep(INGEST_POLL_MS, signal);
  }
  return null;
}

type ThreadEntry = {
  question: string | undefined;
  digest: NewsDigest;
  fromCache: boolean;
};

export type { NewsDigest, ThreadEntry };

export function useNewsStream() {
  const [events, setEvents] = useState<NewsStreamEvent[]>([]);
  const [thread, setThread] = useState<ThreadEntry[]>([]);
  const [status, setStatus] = useState<Status>('idle');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  // 'notice' = an expected end (Stop, today's limit), shown as a plain note, not a red error.
  const [messageTone, setMessageTone] = useState<'error' | 'notice'>('error');
  const [ingest, setIngest] = useState<IngestProgress | null>(null);
  const [catchup, setCatchup] = useState<CatchupQuestion | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // The job this run is waiting for, so Stop can cancel it (D-20).
  const activeJobRef = useRef<string | null>(null);
  // The last request, so a catch-up choice can repeat it.
  const lastRunRef = useRef<{ request: NewsRequest; opts: RunOpts } | null>(null);
  // Ref keeps thread current inside async run() and sync stop()/reset()
  const threadRef = useRef<ThreadEntry[]>([]);

  // Derived from latest thread entry
  const currentEntry = thread[thread.length - 1] ?? null;
  const digest = currentEntry?.digest ?? null;
  const fromCache = currentEntry?.fromCache ?? false;

  function _appendToThread(entry: ThreadEntry) {
    const next = [...threadRef.current, entry];
    threadRef.current = next;
    setThread(next);
  }

  function _replaceThread(entry: ThreadEntry) {
    threadRef.current = [entry];
    setThread([entry]);
  }

  function _clearThread() {
    threadRef.current = [];
    setThread([]);
  }

  /** Restore a previously cached digest without calling the backend */
  function restore(cachedDigest: NewsDigest, question?: string) {
    abortRef.current?.abort();
    abortRef.current = null;
    setIngest(null);
    setCatchup(null);
    _appendToThread({ question, digest: cachedDigest, fromCache: true });
    setStatus('done');
    setEvents([]);
    setErrorMsg(null);
    setMessageTone('error');
  }

  /** Stop an in-flight request; keep existing thread results visible */
  function stop() {
    // Stop also stops a background job this run started, instead of only no longer watching it (D-20).
    if (activeJobRef.current) void cancelIngestJob(activeJobRef.current);
    activeJobRef.current = null;
    abortRef.current?.abort();
    abortRef.current = null;
    setIngest(null);
    setCatchup(null);
    setStatus(threadRef.current.length > 0 ? 'done' : 'idle');
    setEvents([]);
    setErrorMsg(null);
    setMessageTone('error');
  }

  /** Clear the full conversation thread and return to idle */
  function reset() {
    abortRef.current?.abort();
    abortRef.current = null;
    setIngest(null);
    setCatchup(null);
    _clearThread();
    setStatus('idle');
    setEvents([]);
    setErrorMsg(null);
    setMessageTone('error');
  }

  async function run(request: NewsRequest, resumes = 0, opts: RunOpts = {}) {
    lastRunRef.current = { request, opts };
    // Cancel any in-flight request
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setStatus('loading');
    setEvents([]);
    setErrorMsg(null);
    setMessageTone('error');
    setIngest(null);
    setCatchup(null);

    // Build conversation history from existing thread so the backend can avoid
    // repeating topics already covered and search for new angles.
    // A replacing run (Refresh) starts the thread over, so it carries no history.
    const conversation_history = opts.replaceThread ? [] : threadRef.current.map(entry => ({
      question: entry.question,
      topics: entry.digest.topics.map(t => t.label),
    }));

    // IANA timezone (e.g. 'America/Los_Angeles') so the backend can resolve
    // 'today'/'yesterday' day boundaries to the user's local calendar day
    // instead of UTC — see date_utils.resolve_date_range.
    const timezone = getBrowserTimezone();

    const fullRequest = conversation_history.length > 0
      ? { ...request, timezone, conversation_history }
      : { ...request, timezone };

    // Track the digest that arrives during this run so we can append it to the
    // thread on completion (keeping previous entries visible during loading).
    let newDigest: NewsDigest | null = null;
    // If an error event arrives, suppress appending the (empty) digest to the thread
    // so the error message remains visible rather than showing "No results found".
    let hadError = false;
    // Set when the backend handed the summarizing to its background job.
    let ingestJob: IngestProgress | null = null;

    try {
      const res = await fetch('/api/news', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(fullRequest),
        signal: controller.signal,
      });

      // Blocked before the run started (rate limit / budget): JSON, not SSE.
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        // The automatic re-run after a background job may land in the same minute as the run and the
        // catch-up choice (Newsletter: 2 runs/minute): wait it out once instead of showing an error (D-20).
        if (res.status === 429 && resumes > 0 && !opts.retriedRateLimit) {
          const waitMs = Math.min(Number(body.retryAfterSeconds ?? 30), 65) * 1000 + 500;
          await sleep(waitMs, controller.signal);
          if (controller.signal.aborted) return;
          return run(request, resumes, { ...opts, retriedRateLimit: true });
        }
        setErrorMsg(blockedRunMessage(body) ?? body.error ?? `Request failed (HTTP ${res.status})`);
        setStatus('error');
        return;
      }
      if (!res.body) throw new Error('No response body');

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() ?? '';

          for (const line of lines) {
            if (!line.startsWith('data: ')) continue;
            const raw = line.slice(6).trim();
            if (!raw) continue;

            try {
              const event = JSON.parse(raw) as NewsStreamEvent;

              if (event.type === 'ingest') {
                ingestJob = { jobId: event.job_id, status: event.status, total: event.total, done: event.done, failed: 0, error: null };
                activeJobRef.current = event.job_id;
                setIngest(ingestJob);
              } else if (event.type === 'catchup_required') {
                setCatchup({
                  newCount: event.new_count,
                  storedCount: event.stored_count,
                  estimateUsd: event.estimate_usd,
                  inlineLimit: event.inline_limit,
                });
              } else if (event.type === 'done') {
                if (ingestJob) continue; // no digest yet: wait for the job below
                if (newDigest && !hadError) {
                  const entry = { question: request.question, digest: newDigest, fromCache: false };
                  // Refresh: the thread is replaced only now, on success; a failed or
                  // stopped run leaves the previous results on screen.
                  if (opts.replaceThread) _replaceThread(entry);
                  else _appendToThread(entry);
                }
                setStatus(hadError ? 'error' : 'done');
              } else if (event.type === 'error') {
                hadError = true;
                setErrorMsg(event.message);
                setStatus('error');
              } else if (event.type === 'digest') {
                const { type: _, ...digestData } = event;
                newDigest = digestData as NewsDigest;
                setEvents((prev) => [...prev, event]);
              } else {
                setEvents((prev) => [...prev, event]);
              }
            } catch {
              // skip malformed line
            }
          }
        }
      } finally {
        // After Stop the stream is already aborted and cancel() rejects; nothing to do then.
        reader.cancel().catch(() => {});
      }

      if (ingestJob && !hadError) {
        const outcome = await waitForIngestJob(ingestJob.jobId, controller.signal, setIngest);
        activeJobRef.current = null;
        if (!outcome) return; // stopped
        if (outcome.status === 'done' && outcome.failed < outcome.total && resumes < INGEST_MAX_RESUMES) {
          return run(request, resumes + 1, opts); // everything summarized: build the digest
        }
        setMessageTone(['cancelled', 'capped', 'paused'].includes(outcome.status) ? 'notice' : 'error');
        setErrorMsg(
          outcome.status === 'paused' // D-26: AI spend pause; the backend's message says why
            ? `${outcome.error ?? 'AI spend is paused.'} Summaries made so far are saved.`
            : outcome.status === 'cancelled'
            ? `Stopped. ${outcome.done} of ${outcome.total} summaries are saved; click Run to continue.`
            : outcome.status === 'capped'
            ? "Background summarizing stopped at today's spending limit. Summaries made so far are saved; raise today's limit on the Usage page, or click Run tomorrow to continue."
            : `Background summarizing didn't finish (${outcome.error ?? `${outcome.failed} of ${outcome.total} summaries failed`}). Summaries made so far are saved; click Run to continue.`,
        );
        setStatus('error');
      }
    } catch (e) {
      if (e instanceof Error && e.name === 'AbortError') return; // user stopped — stay as-is
      setErrorMsg(e instanceof Error ? e.message : 'Unknown error');
      setStatus('error');
    } finally {
      notifyUsageChanged(); // refresh the usage meter with this run's spend
    }
  }

  /** Answer the catch-up question: repeat the last request with the choice (D-20). */
  function continueCatchup(choice: CatchupChoice) {
    const last = lastRunRef.current;
    if (!last) return;
    setCatchup(null);
    return run({ ...last.request, newsletter_catchup: choice }, 0, last.opts);
  }

  /** Close the catch-up question without running anything. */
  function dismissCatchup() {
    setCatchup(null);
    setStatus(threadRef.current.length > 0 ? 'done' : 'idle');
  }

  /** Stop the background job but keep watching until it reports 'cancelled' (summaries so far are kept). */
  function cancelIngest() {
    if (activeJobRef.current) void cancelIngestJob(activeJobRef.current);
  }

  return {
    events, digest, thread, status, errorMsg, messageTone, fromCache, ingest, catchup,
    run, stop, restore, reset, continueCatchup, dismissCatchup, cancelIngest,
  };
}

interface NewsDisplayProps {
  events: NewsStreamEvent[];
  digest: NewsDigest | null;
  status: Status;
  errorMsg: string | null;
}

export function NewsDisplay({ events, digest, status, errorMsg }: NewsDisplayProps) {
  const searchEvents = events.filter((e) => e.type === 'searching') as Extract<NewsStreamEvent, { type: 'searching' }>[];
  const resultEvents = events.filter((e) => e.type === 'results') as Extract<NewsStreamEvent, { type: 'results' }>[];

  if (status === 'idle') {
    return (
      <div className="text-center py-20 text-muted-foreground text-sm space-y-1">
        <p>Type a question above or choose filters, then click <strong>Run</strong>.</p>
        <p className="text-xs">Your question overrides the filter defaults.</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Search progress badges */}
      {(searchEvents.length > 0 || resultEvents.length > 0) && (
        <div className="space-y-2">
          <p className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
            Search progress
          </p>
          <div className="flex flex-wrap gap-2">
            {searchEvents.map((e, i) => {
              const resultEv = resultEvents[i];
              return (
                <div key={i} className="flex items-center gap-1">
                  <Badge variant="outline" className="text-xs gap-1 font-normal">
                    <Search className="h-2.5 w-2.5" />
                    {e.query}
                  </Badge>
                  {resultEv && (
                    <Badge variant="secondary" className="text-xs gap-1 font-normal">
                      <FileText className="h-2.5 w-2.5" />
                      {resultEv.count}
                    </Badge>
                  )}
                </div>
              );
            })}
            {status === 'loading' && searchEvents.length === 0 && (
              <Badge variant="outline" className="text-xs animate-pulse">
                Searching…
              </Badge>
            )}
          </div>
        </div>
      )}

      {/* Error */}
      {status === 'error' && errorMsg && (
        <div className="flex items-center gap-2 text-destructive text-sm border border-destructive/30 rounded-lg p-3">
          <AlertCircle className="h-4 w-4 flex-shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Results */}
      {digest && <NewsDashboard digest={digest} />}

      {/* Still loading, no digest yet */}
      {status === 'loading' && !digest && searchEvents.length > 0 && (
        <p className="text-xs text-muted-foreground animate-pulse text-center py-4">
          Grouping topics…
        </p>
      )}
    </div>
  );
}

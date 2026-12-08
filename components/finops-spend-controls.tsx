'use client';

// /finops "Spend controls" (decisions D-26, D-29): the AI spend pause, which also turns on by itself at the
// monthly AI limit, and the existing switch for scheduled Newsletter summarizing (the same one as on /usage).

import { useCallback, useEffect, useState } from 'react';
import { Pause, Play } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { formatUsd } from '@/lib/usage-client';
import { formatRelativeTime } from '@/lib/date-utils';
import type { AiPauseState } from '@/lib/ai-pause';

interface SweepStatus {
  enabled: boolean;
}

function ago(ms: number | null): string {
  return ms ? formatRelativeTime(Math.floor(ms / 1000)) : '';
}

export function FinopsSpendControls() {
  const [ai, setAi] = useState<AiPauseState | null>(null);
  const [sweep, setSweep] = useState<SweepStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [a, s] = await Promise.all([
      fetch('/api/finops/ai-pause', { cache: 'no-store' }),
      fetch('/api/newsletter/ingest/status', { cache: 'no-store' }),
    ]);
    if (a.ok) setAi(await a.json());
    else setError(`Could not read the AI spend switch (HTTP ${a.status})`);
    if (s.ok) setSweep(await s.json());
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function act(fn: () => Promise<Response>) {
    setBusy(true);
    setError(null);
    try {
      const r = await fn();
      if (!r.ok) setError(`That didn't work (HTTP ${r.status}); nothing changed.`);
      await load();
    } finally {
      setBusy(false);
    }
  }

  const setAiPause = (action: 'pause' | 'resume') =>
    act(() => fetch('/api/finops/ai-pause', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action }),
    }));
  const setSweepEnabled = (enabled: boolean) =>
    act(() => fetch('/api/newsletter/ingest/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }),
    }));

  const pct = ai ? Math.min(100, (ai.monthSpentUsd / ai.limitUsd) * 100) : 0;
  const over = ai ? ai.monthSpentUsd >= ai.limitUsd : false;

  return (
    <section className="rounded-xl border border-border/60 bg-card p-5 space-y-5">
      <h2 className="text-sm font-semibold">Spend controls</h2>
      {error && <p role="alert" className="text-sm">{error}</p>}

      {ai && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-sm font-medium">
                AI spend:{' '}
                {ai.reason === 'owner' ? 'paused by you'
                  : ai.reason === 'limit' ? "paused automatically (this month's limit reached)"
                  : 'running'}
              </p>
              <p className="text-xs text-muted-foreground">
                Deep Research, News Hub, Newsletter, voice and background summarizing, for everyone including you.
                Saved and cached results still open.
              </p>
            </div>
            {ai.paused ? (
              <Button size="sm" onClick={() => setAiPause('resume')} disabled={busy}>
                <Play className="h-3.5 w-3.5 mr-1.5" /> {over ? 'Resume until month end' : 'Resume'}
              </Button>
            ) : (
              <Button size="sm" variant="outline" onClick={() => setAiPause('pause')} disabled={busy}>
                <Pause className="h-3.5 w-3.5 mr-1.5" /> Pause AI spend
              </Button>
            )}
          </div>
          <div className="flex justify-between text-xs">
            <span className="text-muted-foreground">
              {formatUsd(ai.monthSpentUsd)} of {formatUsd(ai.limitUsd)} AI + search this month (UTC, live)
            </span>
            <span className="tabular-nums">{pct.toFixed(0)}%</span>
          </div>
          <div className="h-2 rounded-full bg-muted overflow-hidden" role="meter" aria-valuemin={0} aria-valuemax={100}
               aria-valuenow={Math.round(pct)} aria-label="Share of the monthly AI limit used">
            <div className="h-full rounded-full" style={{ width: `${pct}%`, background: over ? '#d03b3b' : pct >= 80 ? '#fab219' : '#0ca30c' }} />
          </div>
          <p className="text-[11px] text-muted-foreground">
            Pauses by itself at the limit.
            {ai.overrideMonth === ai.month && ' You resumed it past the limit for the rest of this month.'}
            {' '}Skipped this month: {ai.skipped.count}
            {ai.skipped.count > 0 && ` (last: ${ai.skipped.lastWhat}, ${ago(ai.skipped.lastAt)})`}.
            {ai.updatedBy && ai.updatedBy !== 'system' && ` Last changed by ${ai.updatedBy} ${ago(ai.updatedAt)}.`}
            {' '}The OpenRouter key has its own monthly limit as a backstop.
          </p>
        </div>
      )}

      {sweep && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/40 pt-4">
          <div>
            <p className="text-sm font-medium">Scheduled Newsletter summarizing: {sweep.enabled ? 'on' : 'paused'}</p>
            <p className="text-xs text-muted-foreground">
              Every 30 minutes for every connected mailbox. Runs people start are not affected. Same switch as on Usage.
            </p>
          </div>
          <Button size="sm" variant="outline" onClick={() => setSweepEnabled(!sweep.enabled)} disabled={busy}>
            {sweep.enabled ? <><Pause className="h-3.5 w-3.5 mr-1.5" /> Pause</> : <><Play className="h-3.5 w-3.5 mr-1.5" /> Resume</>}
          </Button>
        </div>
      )}
    </section>
  );
}

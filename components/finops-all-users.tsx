'use client';

// /finops "All users" (decision D-31): each user's AI + search spend this month. Shared Google Cloud cost (hosting,
// secrets, logs) isn't split per user: it is in the totals above as "shared, not allocated".

import { useEffect, useState } from 'react';
import { formatUsd } from '@/lib/usage-client';
import type { FinopsUsers } from '@/lib/finops-users';

const SEGMENT_LABEL = { owner: 'You (owner)', user: 'Members', system: 'Background account' } as const;

export function FinopsAllUsers() {
  const [data, setData] = useState<FinopsUsers | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch('/api/finops/users', { cache: 'no-store' })
      .then(async (r) => (r.ok ? setData(await r.json()) : setError(`Could not load per-user costs (HTTP ${r.status})`)))
      .catch(() => setError('Could not load per-user costs'));
  }, []);

  return (
    <section className="rounded-xl border border-border/60 bg-card p-5">
      <div className="flex items-baseline justify-between gap-3 mb-4">
        <h2 className="text-sm font-semibold">All users</h2>
        {data && <span className="text-xs text-muted-foreground">{data.month} (UTC) · AI + search only</span>}
      </div>
      {error && <p role="alert" className="text-sm">{error}</p>}
      {data && (
        <>
          <p className="text-sm mb-3">
            <span className="font-medium tabular-nums">{formatUsd(data.totalUsd)}</span>
            <span className="text-muted-foreground">
              {' '}this month
              {data.bySegment.length > 0 && ': ' + data.bySegment.map((s) => `${SEGMENT_LABEL[s.segment]} ${formatUsd(s.usd)}`).join(' · ')}
            </span>
          </p>
          {data.users.length === 0 ? (
            <p className="text-sm text-muted-foreground">No AI spend recorded this month.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm tabular-nums">
                <thead className="text-xs text-muted-foreground">
                  <tr>
                    <th className="text-left font-normal pb-2">User</th>
                    <th className="text-left font-normal pb-2">By feature</th>
                    <th className="text-right font-normal pb-2">This month</th>
                  </tr>
                </thead>
                <tbody>
                  {data.users.map((u) => (
                    <tr key={u.userId} className="border-t border-border/40 align-top">
                      <td className="py-2 pr-3">
                        {u.label}
                        <span className="block text-[11px] text-muted-foreground">{SEGMENT_LABEL[u.segment]}</span>
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {u.byFeature.map((f) => `${f.label} ${formatUsd(f.usd)}`).join(' · ')}
                      </td>
                      <td className="py-2 text-right">{formatUsd(u.totalUsd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="text-[11px] text-muted-foreground mt-3">
            Google Cloud hosting, secrets and logs are shared, not split per user. Each user sees only their own spend on
            Usage. Per-user rows stay in this app; the cost report gets totals by group only.
          </p>
        </>
      )}
    </section>
  );
}

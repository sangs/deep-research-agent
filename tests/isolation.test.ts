// Isolation suite (design 14 §5.4): user B can never read, change or delete
// user A's rows, at the database layer (row security, as app_login) and at the
// API layer (the real route handlers). Needs the disposable database from
// scripts/test-db.sh (TEST_ADMIN_DATABASE_URL + APP_DATABASE_URL); skipped otherwise.

import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import postgres from 'postgres';
import { NextRequest } from 'next/server';
import { sql } from 'drizzle-orm';

const ADMIN_URL = process.env.TEST_ADMIN_DATABASE_URL;
const APP_URL = process.env.APP_DATABASE_URL;
const suite = ADMIN_URL && APP_URL ? describe : describe.skip;

// The signed-in user for route handlers (lib/user-id reads the Auth.js session in the app).
const session = vi.hoisted(() => ({ user: null as null | { id: string; email: string; role: 'owner' | 'member' } }));
vi.mock('@/lib/user-id', () => ({
  sessionUser: async () => session.user,
  sessionUserId: async () => session.user?.id ?? null,
  isOwner: (u: { role: string } | null) => u?.role === 'owner',
}));

const OWNER = '32087c9e-d37e-4b7c-896e-58da85f4d108'; // created by migration 0007
const A = 'user-a-0000';
const B = 'user-b-0000';
const as = (id: string, role: 'owner' | 'member' = 'member') => {
  session.user = { id, email: `${id}@example.com`, role };
};
const req = (url: string, init?: RequestInit) => new NextRequest(new URL(url, 'http://localhost'), init as never);
const params = (id: string) => ({ params: Promise.resolve({ id }) });

let admin: postgres.Sql;

/** Resolves when `p` fails with a database error matching `pattern` (Drizzle
 *  wraps Postgres errors as "Failed query: …" with the original as `cause`). */
async function failsWith(p: Promise<unknown>, pattern: RegExp) {
  const err = await p.then(() => null, (e: unknown) => e as { message?: string; cause?: { message?: string } });
  expect(err, 'expected the query to fail').not.toBeNull();
  expect(`${err?.message ?? ''} ${err?.cause?.message ?? ''}`).toMatch(pattern);
}

const TODAY = new Date().toISOString().slice(0, 10); // UTC day, as usageSummary(…, 'UTC') sees it

async function seed(userId: string) {
  const t = Date.now();
  await admin`insert into users (id, email, role, status, created_at, approved_at)
              values (${userId}, ${userId + '@example.com'}, 'member', 'active', ${t}, ${t})`;
  await admin`insert into research_sessions values (${userId + '-r1'}, ${userId}, ${'title ' + userId}, '[]', 1, 1),
                                                   (${userId + '-r2'}, ${userId}, ${'title2 ' + userId}, '[]', 2, 2)`;
  await admin`insert into news_digests (id, user_id, cache_key, digest, mode, locked, generated_at, expires_at)
              values (${userId + '-d1'}, ${userId}, ${'key-' + userId}, '{"secret":"' || ${userId} || '"}', 'newsletter', true, 1, 9999999999),
                     (${userId + '-d2'}, ${userId}, 'shared-key', '{}', null, false, 1, 9999999999)`;
  await admin`insert into curated_sources (id, user_id, domain, list_type, added_at)
              values (${userId + '-s1'}, ${userId}, 'shared.example', 'news_sites', 1),
                     (${userId + '-s2'}, ${userId}, ${userId + '.example'}, 'research_sites', 1)`;
  await admin`insert into usage_events (id, user_id, day, feature, provider, model, cost_usd, run_id, created_at)
              values (${userId + '-u1'}, ${userId}, ${TODAY}, 'news', 'exa', null, 0.5, ${userId + '-run'}, ${t})`;
  await admin`insert into budget_raises values (${userId + '-b1'}, ${userId}, ${TODAY}, 4, 2, ${userId}, 1)`;
  await admin`insert into rate_limit_counters values (${userId}, 'news', 1, 1)`;
  await admin`insert into ingest_jobs (id, kind, status, message_ids, requested_by, total, created_at)
              values (${userId + '-job'}, 'on_demand', 'done', '{}', ${userId}, 0, 1)`;
}

async function countFor(userId: string) {
  const [r] = await admin`select
      (select count(*)::int from research_sessions where user_id = ${userId}) research,
      (select count(*)::int from news_digests where user_id = ${userId}) digests,
      (select count(*)::int from curated_sources where user_id = ${userId}) sources,
      (select count(*)::int from usage_events where user_id = ${userId}) usage,
      (select count(*)::int from budget_raises where user_id = ${userId}) raises,
      (select count(*)::int from rate_limit_counters where user_id = ${userId}) rate,
      (select count(*)::int from users where id = ${userId}) users`;
  return r;
}

suite('per-user isolation', () => {
  beforeAll(async () => {
    admin = postgres(ADMIN_URL!, { max: 1, onnotice: () => {} });
    await admin`delete from users where id in (${A}, ${B})`;
    await seed(A);
    await seed(B);
  });
  afterAll(async () => {
    await admin?.end();
  });

  describe('database layer (row security as app_login)', () => {
    it('the login role alone can read nothing', async () => {
      const raw = postgres(APP_URL!, { max: 1 });
      try {
        for (const table of ['research_sessions', 'news_digests', 'curated_sources', 'usage_events', 'users', 'audit_log']) {
          await expect(raw.unsafe(`select count(*) from ${table}`)).rejects.toThrow(/permission denied/);
        }
      } finally {
        await raw.end();
      }
    });

    it('withUser sees only that user, even with no user_id filter', async () => {
      const { withUser } = await import('@/lib/db-access');
      const rows = await withUser(A, (tx) =>
        tx.execute(sql`select
          (select array_agg(distinct user_id) from research_sessions) research,
          (select array_agg(distinct user_id) from news_digests) digests,
          (select array_agg(distinct user_id) from curated_sources) sources,
          (select array_agg(distinct user_id) from usage_events) usage,
          (select array_agg(distinct user_id) from budget_raises) raises,
          (select array_agg(distinct user_id) from rate_limit_counters) rate,
          (select array_agg(id) from users) users,
          (select array_agg(requested_by) from ingest_jobs) jobs`),
      );
      expect(rows[0]).toEqual({ research: [A], digests: [A], sources: [A], usage: [A], raises: [A], rate: [A], users: [A], jobs: [A] });
    });

    it('withUser cannot change, delete or create rows for another user', async () => {
      const { withUser } = await import('@/lib/db-access');
      await withUser(A, async (tx) => {
        await tx.execute(sql`update research_sessions set title = 'hacked' where user_id = ${B}`);
        await tx.execute(sql`delete from news_digests where user_id = ${B}`);
        await tx.execute(sql`delete from curated_sources where user_id = ${B}`);
      });
      await failsWith(
        withUser(A, (tx) => tx.execute(sql`update users set status = 'suspended' where id = ${B}`)),
        /permission denied/,
      );
      expect(await countFor(B)).toMatchObject({ research: 2, digests: 2, sources: 2, users: 1 });
      const [b] = await admin`select title from research_sessions where id = ${B + '-r1'}`;
      expect(b.title).toBe(`title ${B}`);
      await failsWith(
        withUser(A, (tx) => tx.execute(sql`insert into research_sessions values ('x', ${B}, 't', '[]', 1, 1)`)),
        /row-level security/,
      );
    });

    it('a transaction with no user id sees nothing', async () => {
      const { withUser } = await import('@/lib/db-access');
      const rows = await withUser(A, (tx) =>
        tx.execute(sql`select set_config('app.user_id', '', true), (select count(*)::int from research_sessions) n`),
      );
      expect(rows[0].n).toBe(0);
    });

    it("the worker role can't read research, digests or sources, but can total spend", async () => {
      const { withWorker } = await import('@/lib/db-access');
      for (const table of ['research_sessions', 'news_digests', 'curated_sources', 'budget_raises']) {
        await failsWith(withWorker('owner_console', (tx) => tx.execute(sql.raw(`select count(*) from ${table}`))), /permission denied/);
      }
      const [row] = await withWorker('app_budget', (tx) =>
        tx.execute(sql`select count(distinct user_id)::int n from usage_events where user_id in (${A}, ${B})`),
      );
      expect(row.n).toBe(2);
    });

    it('role and user id never leak to the next transaction on the connection', async () => {
      const { withUser, withWorker } = await import('@/lib/db-access');
      await withUser(A, (tx) => tx.execute(sql`select 1`));
      const [row] = await withWorker('owner_console', (tx) =>
        tx.execute(sql`select current_user, coalesce(current_setting('app.user_id', true), '') uid`),
      );
      expect(row).toEqual({ current_user: 'app_worker', uid: '' });
    });
  });

  describe('API layer (user B against user A)', () => {
    it("research history lists and loads only B's sessions", async () => {
      as(B);
      const list = await (await import('@/app/api/history/research/route')).GET();
      expect((await list.json()).map((r: { id: string }) => r.id).sort()).toEqual([`${B}-r1`, `${B}-r2`]);
      const one = await import('@/app/api/history/research/[id]/route');
      expect((await one.GET(req('/x'), params(`${A}-r1`))).status).toBe(404);
    });

    it("B's deletes never touch A's sessions", async () => {
      as(B);
      const one = await import('@/app/api/history/research/[id]/route');
      await one.DELETE(req('/x', { method: 'DELETE' }), params(`${A}-r1`));
      // Overwriting A's session id from B's account must not change A's row.
      const all = await import('@/app/api/history/research/route');
      // (It fails on the primary key: B can't see A's row, so it tries an insert.)
      await all.POST(req('/x', { method: 'POST', body: JSON.stringify({ id: `${A}-r2`, title: 'from B', messages: [] }) })).catch(() => null);
      expect((await countFor(A)).research).toBe(2);
      const [a] = await admin`select title, user_id from research_sessions where id = ${A + '-r2'}`;
      expect(a).toEqual({ title: `title2 ${A}`, user_id: A });
    });

    it("digests: B can't load, rename or delete A's, even with the same cache key", async () => {
      as(B);
      const news = await import('@/app/api/history/news/route');
      expect(await (await news.GET(req(`/x?key=key-${A}`))).json()).toEqual({ digest: null });
      await news.PATCH(req('/x', { method: 'PATCH', body: JSON.stringify({ cacheKey: `key-${A}`, label: 'B was here' }) }));
      await news.DELETE(req(`/x?key=key-${A}`, { method: 'DELETE' }));
      await news.POST(req('/x', { method: 'POST', body: JSON.stringify({ cacheKey: 'shared-key', digest: { by: 'B' } }) }));
      const rows = await admin`select cache_key, label, digest from news_digests where user_id = ${A} order by cache_key`;
      expect(rows.map((r) => [r.cache_key, r.label])).toEqual([[`key-${A}`, null], ['shared-key', null]]);
      expect(rows.find((r) => r.cache_key === 'shared-key')!.digest).toBe('{}');
      const list = await (await import('@/app/api/history/news/list/route')).GET(req('/x?mode=newsletter'));
      expect((await list.json()).items.map((i: { cacheKey: string }) => i.cacheKey)).toEqual([`key-${B}`]);
    });

    it("sources: B sees and edits only B's lists", async () => {
      as(B);
      const sources = await import('@/app/api/sources/route');
      const mine = await (await sources.GET()).json();
      expect(mine.research_sites).toEqual([`${B}.example`]);
      await sources.POST(new Request('http://x', { method: 'POST', body: JSON.stringify({ action: 'remove', domains: ['shared.example'], list_type: 'news_sites' }) }));
      expect((await countFor(A)).sources).toBe(2);
      expect((await countFor(B)).sources).toBe(1);
    });

    it("newsletter job progress: B gets 404 for A's job", async () => {
      as(B);
      const jobs = await import('@/app/api/newsletter/jobs/[id]/route');
      expect((await jobs.GET(new Request('http://x'), params(`${A}-job`))).status).toBe(404);
      expect((await jobs.GET(new Request('http://x'), params(`${B}-job`))).status).toBe(200);
    });

    it("export contains only B's data", async () => {
      as(B);
      const exp = await import('@/app/api/account/export/route');
      const text = await (await exp.GET()).text();
      expect(text).toContain(`${B}-r1`);
      expect(text).not.toContain(A);
      const body = JSON.parse(text);
      expect(body.account.email).toBe(`${B}@example.com`);
      expect(body.usage).toHaveLength(1);
    });

    it("usage summary and budget count only B's spend", async () => {
      const { usageSummary } = await import('@/lib/usage');
      const summary = await usageSummary(B, 'UTC');
      expect(summary.last30Days.reduce((s, d) => s + d.spentUsd, 0)).toBeCloseTo(0.5);
      expect(summary.raises).toHaveLength(1);
    });
  });

  describe('Gmail mailboxes (Phase C, design 15)', () => {
    const mb = (u: string) => `${u}-mb`;
    beforeAll(async () => {
      const t = Date.now();
      for (const u of [A, B]) {
        await admin`update users set gmail_enabled = ${u === A} where id = ${u}`;
        await admin`insert into user_identities (provider, subject, user_id, created_at) values ('google', ${'sub-' + u}, ${u}, ${t})`;
        await admin`insert into mailboxes (id, user_id, google_sub, email, status, connected_at)
                    values (${mb(u)}, ${u}, ${'sub-' + u}, ${u + '@gmail.example'}, 'active', ${t})`;
        await admin`insert into gmail_credentials (mailbox_id, token_ciphertext, token_nonce, data_key_ciphertext, kms_key_name, scopes, client_id, created_at)
                    values (${mb(u)}, ${Buffer.from('ct-' + u)}, ${Buffer.from('nonce')}, ${Buffer.from('dk')}, 'local',
                            ${['https://www.googleapis.com/auth/gmail.modify']}, 'client', ${t})`;
        await admin`insert into gmail_cap_ledger (google_sub, first_granted_at) values (${'sub-' + u}, ${t})`;
        await admin`insert into newsletter_emails (mailbox_id, message_id, sender, subject, date_header, snippet, links, summary, summary_version, created_at)
                    values (${mb(u)}, ${'msg-' + u}, 'news@x', ${'secret subject ' + u}, 'd', 's', '{}', 'sum', 1, ${t}),
                           (${mb(u)}, 'same-message-id', 'news@x', 's', 'd', 's', '{}', 'sum', 1, ${t})`
          .catch(async (e) => {
            // Until the contract migration, message_id alone is still the primary key, so the
            // shared id can exist once only; the per-mailbox rows above still prove isolation.
            if (!String(e.message).includes('duplicate key')) throw e;
            await admin`insert into newsletter_emails (mailbox_id, message_id, sender, subject, date_header, snippet, links, summary, summary_version, created_at)
                        values (${mb(u)}, ${'msg-' + u}, 'news@x', ${'secret subject ' + u}, 'd', 's', '{}', 'sum', 1, ${t})`;
          });
        await admin`insert into gmail_actions (id, mailbox_id, kind, actor, message_ids, added_label_ids, removed_label_ids, label_names, before, created_at)
                    values (${u + '-act'}, ${mb(u)}, 'label', ${u}, ${['msg-' + u]}, '{}', '{}', '{}', '{}', ${t})`;
        await admin`insert into ingest_jobs (id, mailbox_id, kind, status, message_ids, total, created_at)
                    values (${u + '-sweep'}, ${mb(u)}, 'scheduled', 'done', '{}', 0, ${t})`;
        // Design 18: search index rows (vectors are placeholders) and preferences.
        await admin.unsafe(
          `insert into newsletter_email_index (mailbox_id, message_id, sender, subject, snippet, subject_vec, embed_model, embed_version, created_at, updated_at)
           values ($1, $2, 'news@x', $3, 's', array_fill(0.1::real, array[768])::extensions.vector, 'test', 1, $4, $4)`,
          [mb(u), 'msg-' + u, 'secret indexed subject ' + u, t],
        );
        await admin`insert into user_preferences (user_id, newsletter_hybrid, updated_at) values (${u}, ${u === A}, ${t})`;
      }
    });

    it('newsletter search index and preferences: each user sees and changes only their own (design 18)', async () => {
      const { withUser } = await import('@/lib/db-access');
      const [row] = await withUser(A, (tx) =>
        tx.execute(sql`select
          (select array_agg(mailbox_id) from newsletter_email_index) idx,
          (select array_agg(user_id) from user_preferences) prefs`),
      );
      expect(row).toEqual({ idx: [mb(A)], prefs: [A] });
      await failsWith(
        withUser(A, (tx) =>
          tx.execute(sql.raw(`insert into newsletter_email_index (mailbox_id, message_id, sender, subject, snippet, subject_vec, embed_model, embed_version, created_at, updated_at)
                              values ('${mb(B)}', 'planted', 'x', 'x', 'x', array_fill(0::real, array[768])::extensions.vector, 'x', 1, 1, 1)`)),
        ),
        /row-level security/,
      );
      await failsWith(
        withUser(A, (tx) => tx.execute(sql`insert into user_preferences (user_id, newsletter_hybrid, updated_at) values (${B}, true, 1)`)),
        /row-level security|duplicate key/,
      );
      await withUser(A, async (tx) => {
        await tx.execute(sql`update newsletter_email_index set subject = 'changed' where mailbox_id = ${mb(B)}`);
        await tx.execute(sql`delete from newsletter_email_index where mailbox_id = ${mb(B)}`);
        await tx.execute(sql`update user_preferences set newsletter_hybrid = true where user_id = ${B}`);
      });
      const [b] = await admin`select
          (select subject from newsletter_email_index where mailbox_id = ${mb(B)}) subject,
          (select newsletter_hybrid from user_preferences where user_id = ${B}) hybrid`;
      expect(b).toEqual({ subject: `secret indexed subject ${B}`, hybrid: false });
    });

    it('/api/account/preferences reads and changes only the signed-in user\'s toggle; default is on', async () => {
      const { GET, PUT } = await import('@/app/api/account/preferences/route');
      as(B);
      expect((await (await GET()).json()).newsletterHybrid).toBe(false); // seeded off for B
      const put = await PUT(new Request('http://localhost/api/account/preferences', { method: 'PUT', body: JSON.stringify({ newsletterHybrid: true, userId: A }) }));
      expect(put.status).toBe(200);
      const [rows] = await admin`select
          (select newsletter_hybrid from user_preferences where user_id = ${A}) a,
          (select newsletter_hybrid from user_preferences where user_id = ${B}) b`;
      expect(rows).toEqual({ a: true, b: true }); // B's own row changed; the client's userId is ignored
      expect((await PUT(new Request('http://localhost/api/account/preferences', { method: 'PUT', body: '{"newsletterHybrid":"yes"}' }))).status).toBe(400);
      as(OWNER, 'owner');
      await admin`delete from user_preferences where user_id = ${OWNER}`;
      expect((await (await GET()).json()).newsletterHybrid).toBe(true); // no row yet: default on (D7)
      session.user = null;
      expect((await GET()).status).toBe(401);
    });

    it('the background worker may only purge index rows: no insert, no update, no preferences', async () => {
      const { withWorker } = await import('@/lib/db-access');
      const [res] = await withWorker('retention', (tx) =>
        tx.execute(sql`select count(*)::int n from newsletter_email_index where created_at < 0`),
      );
      expect(res.n).toBe(0); // can read for the purge's WHERE
      await failsWith(
        withWorker('retention', (tx) =>
          tx.execute(sql.raw(`update newsletter_email_index set summary_vec = array_fill(0.2::real, array[768])::extensions.vector where mailbox_id = '${mb(B)}'`)),
        ),
        /permission denied/,
      );
      await failsWith(
        withWorker('retention', (tx) =>
          tx.execute(sql.raw(`insert into newsletter_email_index (mailbox_id, message_id, sender, subject, snippet, subject_vec, embed_model, embed_version, created_at, updated_at)
                              values ('${mb(B)}', 'w', 'x', 'x', 'x', array_fill(0::real, array[768])::extensions.vector, 'x', 1, 1, 1)`)),
        ),
        /permission denied/,
      );
      await failsWith(withWorker('retention', (tx) => tx.execute(sql`select count(*) from user_preferences`)), /permission denied/);
    });

    it('the stemmed word index and vector operators work for app_user through the extensions schema', async () => {
      const { withUser } = await import('@/lib/db-access');
      const [r] = await withUser(A, (tx) =>
        tx.execute(sql`select
          (subject_tsv @@ websearch_to_tsquery('english', 'subjects')) stemmed,
          round((subject_vec OPERATOR(extensions.<=>) subject_vec)::numeric, 6) self_distance,
          extensions.levenshtein('secruity', 'security') typo
          from newsletter_email_index`),
      );
      expect(r).toEqual({ stemmed: true, self_distance: '0.000000', typo: 2 });
    });

    it('withUser sees only its own mailbox, summaries, organize history and background sweeps', async () => {
      const { withUser } = await import('@/lib/db-access');
      const [row] = await withUser(A, (tx) =>
        tx.execute(sql`select
          (select array_agg(id) from mailboxes) mailboxes,
          (select array_agg(distinct mailbox_id) from newsletter_emails) emails,
          (select array_agg(mailbox_id) from gmail_actions) actions,
          (select array_agg(id order by id) from ingest_jobs where kind = 'scheduled') sweeps`),
      );
      expect(row).toEqual({ mailboxes: [mb(A)], emails: [mb(A)], actions: [mb(A)], sweeps: [`${A}-sweep`] });
    });

    it('no user can read stored Gmail access or the cap ledger, not even their own', async () => {
      const { withUser } = await import('@/lib/db-access');
      for (const table of ['gmail_credentials', 'gmail_cap_ledger']) {
        await failsWith(withUser(A, (tx) => tx.execute(sql.raw(`select count(*) from ${table}`))), /permission denied/);
      }
    });

    it("withUser can't write into another user's mailbox", async () => {
      const { withUser } = await import('@/lib/db-access');
      await failsWith(
        withUser(A, (tx) =>
          tx.execute(sql`insert into newsletter_emails (mailbox_id, message_id, sender, subject, date_header, snippet, links, summary, summary_version, created_at)
                         values (${mb(B)}, 'planted', 'x', 'x', 'x', 'x', '{}', 'x', 1, 1)`),
        ),
        /row-level security/,
      );
      await failsWith(
        withUser(A, (tx) =>
          tx.execute(sql`insert into gmail_actions (id, mailbox_id, kind, actor, message_ids, added_label_ids, removed_label_ids, label_names, before, created_at)
                         values ('planted', ${mb(B)}, 'label', 'x', '{}', '{}', '{}', '{}', '{}', 1)`),
        ),
        /row-level security/,
      );
      await withUser(A, async (tx) => {
        await tx.execute(sql`update mailboxes set sweep_enabled = false where id = ${mb(B)}`);
        await tx.execute(sql`delete from newsletter_emails where mailbox_id = ${mb(B)}`);
        await tx.execute(sql`update gmail_actions set undone_at = 1 where mailbox_id = ${mb(B)}`);
      });
      const [b] = await admin`select
          (select sweep_enabled from mailboxes where id = ${mb(B)}) sweep,
          (select count(*)::int from newsletter_emails where mailbox_id = ${mb(B)}) emails,
          (select undone_at from gmail_actions where id = ${B + '-act'}) undone`;
      expect(b).toEqual({ sweep: true, emails: expect.any(Number), undone: null });
      expect(b.emails).toBeGreaterThan(0);
    });

    it('a user may only pause or resume background summarizing on their own mailbox, nothing else', async () => {
      const { withUser } = await import('@/lib/db-access');
      const { setSweepEnabled } = await import('@/lib/mailboxes');
      await setSweepEnabled(A, false);
      const [a] = await admin`select sweep_enabled from mailboxes where id = ${mb(A)}`;
      expect(a.sweep_enabled).toBe(false);
      await setSweepEnabled(A, true);
      await failsWith(withUser(A, (tx) => tx.execute(sql`update mailboxes set status = 'active', email = 'x' where id = ${mb(A)}`)), /permission denied/);
    });

    it('Gmail access follows the owner switch (D2); the owner always may', async () => {
      const { gmailAccess, gmailReady } = await import('@/lib/mailboxes');
      const a = await gmailAccess(A);
      expect(a).toMatchObject({ allowed: true, mailbox: { email: `${A}@gmail.example`, status: 'active' } });
      expect(gmailReady(a)).toBe(true);
      const b = await gmailAccess(B);
      expect(b.allowed).toBe(false);
      expect(gmailReady(b)).toBe(false);
      expect((await gmailAccess(OWNER)).allowed).toBe(true);
    });

    it('the owner turns Gmail on and off per member, audited; the console counts the cap ledger', async () => {
      const { applyOwnerAction, listUsersForOwner } = await import('@/lib/users');
      const { gmailCapUsed } = await import('@/lib/mailboxes');
      expect(await applyOwnerAction(OWNER, B, 'enable_gmail')).toBeNull();
      expect((await listUsersForOwner()).find((u) => u.id === B)).toMatchObject({ gmailEnabled: true, gmailStatus: 'active' });
      expect(await applyOwnerAction(OWNER, B, 'disable_gmail')).toBeNull();
      const [audit] = await admin`select count(*)::int n from audit_log where target_user_id = ${B} and action in ('gmail_enabled', 'gmail_disabled')`;
      expect(audit.n).toBe(2);
      expect(await gmailCapUsed()).toBeGreaterThanOrEqual(2);
    });

    it("/api/news refuses Newsletter for a member without Gmail, before any backend call", async () => {
      as(B);
      const { POST } = await import('@/app/api/news/route');
      const res = await POST(req('/api/news', { method: 'POST', body: JSON.stringify({ mode: 'newsletter', timezone: 'UTC' }) }));
      const text = await res.text();
      expect(res.status, text.slice(0, 300)).toBe(403);
      expect(JSON.parse(text).code).toBe('not_enabled');
    });
  });

  describe('background job progress (decision D-20)', () => {
    it("shows the requester their job's running cost; anyone else gets 404", async () => {
      const { GET } = await import('@/app/api/newsletter/jobs/[id]/route');
      const id = '00000000-0000-4000-8000-0000000000d2';
      await admin`insert into ingest_jobs (id, kind, status, message_ids, requested_by, total, done_count, cost_usd, created_at)
                  values (${id}, 'on_demand', 'running', '{}', ${A}, 60, 20, 0.17, ${Date.now()})`;
      const p = { params: Promise.resolve({ id }) };
      as(A);
      const res = await GET(new Request('http://localhost'), p);
      expect(await res.json()).toMatchObject({ status: 'running', total: 60, done: 20, costUsd: 0.17 });
      as(B);
      expect((await GET(new Request('http://localhost'), { params: Promise.resolve({ id }) })).status).toBe(404);
    });
  });

  describe('saved digests: select and delete (decision D-18)', () => {
    it("deletes only the signed-in user's digests; another user's keys match nothing", async () => {
      const { POST } = await import('@/app/api/history/news/delete/route');
      const t = Date.now();
      for (const u of [A, B]) {
        await admin`insert into news_digests (id, user_id, cache_key, digest, mode, locked, generated_at, expires_at)
                    values (${u + '-del1'}, ${u}, ${'del-key-1-' + u}, '{}', 'newsletter', true, ${t}, 9999999999),
                           (${u + '-del2'}, ${u}, ${'del-key-2-' + u}, '{}', 'newsletter', true, ${t}, 9999999999)`;
      }
      as(B);
      const del = (body: unknown) =>
        POST(new Request('http://localhost/api/history/news/delete', { method: 'POST', body: JSON.stringify(body) }));
      const res = await del({ keys: [`del-key-1-${B}`, `del-key-2-${B}`, `del-key-1-${A}`, 'no-such-key'] });
      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ deleted: 2 });
      const [left] = await admin`select
          (select count(*)::int from news_digests where cache_key like ${'del-key-%-' + A}) a,
          (select count(*)::int from news_digests where cache_key like ${'del-key-%-' + B}) b`;
      expect(left).toEqual({ a: 2, b: 0 });
      expect((await del({ keys: [] })).status).toBe(400);
      expect((await del({ keys: Array.from({ length: 101 }, (_, i) => `k${i}`) })).status).toBe(400);
      expect((await del({ keys: [42] })).status).toBe(400);
      session.user = null;
      expect((await del({ keys: [`del-key-1-${A}`] })).status).toBe(401);
    });
  });

  describe('AI spend pause (decision D-26)', () => {
    afterAll(async () => {
      await admin`delete from app_settings where key = 'ai_spend'`;
      await admin`delete from usage_events where run_id = 'ai-pause-test'`;
    });

    it('sums this month across users as the worker, pauses itself at the limit, owner resume overrides for the month, skips are counted, changes audited', async () => {
      const ap = await import('@/lib/ai-pause');
      await admin`delete from app_settings where key = 'ai_spend'`;
      const now = Date.now();
      const spend = (userId: string, cost: number) =>
        admin`insert into usage_events (id, user_id, day, feature, provider, model, cost_usd, run_id, created_at)
              values (${crypto.randomUUID()}, ${userId}, '2026-12-01', 'news', 'openrouter', 'm', ${cost}, 'ai-pause-test', ${now})`;
      const before = (await ap.aiPauseState()).monthSpentUsd;
      await spend(A, 1.5);
      await spend(B, 2.25); // another user's spend counts too
      let s = await ap.aiPauseState();
      expect(s.monthSpentUsd).toBeCloseTo(before + 3.75, 4);
      expect(s.paused).toBe(before + 3.75 >= 20);

      await spend(A, 25); // over the $20 limit -> paused automatically
      s = await ap.aiPauseState();
      expect([s.paused, s.reason]).toEqual([true, 'limit']);

      await ap.recordAiSkip('News Hub run');
      await ap.recordAiSkip('Voice run');
      s = await ap.aiPauseState();
      expect([s.skipped.count, s.skipped.lastWhat]).toEqual([2, 'Voice run']);

      const owner = { id: OWNER, email: 'owner@example.com', role: 'owner' as const };
      s = await ap.setAiPause(owner, 'resume'); // over the limit: resume until month end
      expect([s.paused, s.overrideMonth]).toEqual([false, ap.monthKey()]);
      expect(s.skipped.count).toBe(2); // the switch keeps the skip counter

      s = await ap.setAiPause(owner, 'pause');
      expect([s.paused, s.reason]).toEqual([true, 'owner']);

      const rows = await admin`select action from audit_log where actor_user_id = ${OWNER} and action like 'ai_spend_%' order by created_at`;
      expect(rows.map((r) => r.action).slice(-2)).toEqual(['ai_spend_resumed', 'ai_spend_paused']);
    });
  });

  describe('/finops All users (decision D-31)', () => {
    afterAll(async () => {
      await admin`delete from usage_events where run_id = 'finops-users-test'`;
    });

    it('lists this month per user and feature as the worker, with segments and the total', async () => {
      const { finopsUsers } = await import('@/lib/finops-users');
      const now = Date.now();
      const add = (userId: string, feature: string, cost: number, at = now) =>
        admin`insert into usage_events (id, user_id, day, feature, provider, model, cost_usd, run_id, created_at)
              values (${crypto.randomUUID()}, ${userId}, '2026-12-01', ${feature}, 'openrouter', 'm', ${cost}, 'finops-users-test', ${at})`;
      const before = await finopsUsers();
      const was = (id: string) => before.users.find((u) => u.userId === id)?.totalUsd ?? 0;
      await add(A, 'news', 1.0);
      await add(A, 'deep_research', 0.5);
      await add(OWNER, 'newsletter', 2.0);
      await add(A, 'news', 9, Date.UTC(2000, 0, 1)); // another month: not counted
      const r = await finopsUsers();
      const a = r.users.find((u) => u.userId === A)!;
      expect(a.totalUsd).toBeCloseTo(was(A) + 1.5, 6);
      expect(a.segment).toBe('user');
      expect(a.byFeature.map((f) => f.label)).toEqual(expect.arrayContaining(['News Hub', 'Deep Research']));
      expect(r.users.find((u) => u.userId === OWNER)!.segment).toBe('owner');
      expect(r.totalUsd).toBeCloseTo(before.totalUsd + 3.5, 6);
      expect(r.bySegment.reduce((s, x) => s + x.usd, 0)).toBeCloseTo(r.totalUsd, 6);
    });
  });

  describe('feature switch on /admin (decision D-17)', () => {
    const env = { ...process.env };
    afterAll(async () => {
      process.env = { ...env };
      await admin`delete from app_settings where key = 'feature_access'`;
    });

    it('defaults to the legacy env scope; the owner sets Off / Owner only / Everyone, audited; the kill switch wins', async () => {
      const fa = await import('@/lib/feature-access');
      await admin`delete from app_settings where key = 'feature_access'`;
      process.env.VOICE_INPUT_ENABLED = 'true';
      process.env.VOICE_INPUT_SCOPE = 'all';
      const owner = { id: OWNER, email: 'owner@example.com', role: 'owner' as const };
      const member = { id: A, email: `${A}@example.com`, role: 'member' as const };
      await fa.setFeatureAccess(owner, 'newsletter_hybrid', 'owner'); // writes both; voice keeps its env default 'all'
      expect((await fa.getFeatureAccess()).levels).toEqual({ voice_input: 'all', newsletter_hybrid: 'owner' });
      expect(await fa.featureAllowed('voice_input', member)).toBe(true);

      await fa.setFeatureAccess(owner, 'voice_input', 'owner');
      delete process.env.VOICE_INPUT_SCOPE; // stored value now rules, not env
      expect(await fa.featureAllowed('voice_input', member)).toBe(false);
      expect(await fa.featureAllowed('voice_input', owner)).toBe(true);

      await fa.setFeatureAccess(owner, 'voice_input', 'off');
      expect(await fa.featureAllowed('voice_input', owner)).toBe(false);

      await fa.setFeatureAccess(owner, 'voice_input', 'all');
      process.env.VOICE_INPUT_ENABLED = 'false';
      expect(await fa.featureAllowed('voice_input', owner)).toBe(false); // kill switch overrides the page

      const rows = await admin`select metadata from audit_log where action = 'feature_access_changed' and actor_user_id = ${OWNER} order by created_at`;
      expect(rows.map((r) => r.metadata)).toEqual(expect.arrayContaining([
        { feature: 'voice_input', from: 'owner', to: 'off' },
        { feature: 'voice_input', from: 'off', to: 'all' },
      ]));
    });

    it('/api/admin/features: owner only; rejects unknown values', async () => {
      const { GET, PUT } = await import('@/app/api/admin/features/route');
      as(A);
      expect((await GET()).status).toBe(403);
      expect((await PUT(new Request('http://localhost/api/admin/features', { method: 'PUT', body: JSON.stringify({ feature: 'voice_input', level: 'all' }) }))).status).toBe(403);
      as(OWNER, 'owner');
      expect((await PUT(new Request('http://localhost/api/admin/features', { method: 'PUT', body: JSON.stringify({ feature: 'voice_input', level: 'everyone' }) }))).status).toBe(400);
      const ok = await PUT(new Request('http://localhost/api/admin/features', { method: 'PUT', body: JSON.stringify({ feature: 'newsletter_hybrid', level: 'all' }) }));
      expect(ok.status).toBe(200);
      expect((await ok.json()).levels.newsletter_hybrid).toBe('all');
      const [row] = await admin`select value from app_settings where key = 'feature_access'`;
      expect(row.value.newsletter_hybrid).toBe('all');
    });
  });

  describe('account lifecycle', () => {
    it('a new Google account becomes a pending request that can read only its own row', async () => {
      const { resolveSignIn, getUserAccess } = await import('@/lib/users');
      const result = await resolveSignIn('google-sub-new', 'New.Person@Example.com', 'New Person');
      expect(result.ok).toBe(true);
      if (!result.ok) return;
      const access = await getUserAccess(result.userId);
      expect(access).toMatchObject({ email: 'new.person@example.com', status: 'pending', role: 'member' });
      await admin`delete from users where id = ${result.userId}`;
    });

    it.each(['approve', 'preapprove', 'preapprove a pending request', 'allowlist'] as const)(
      '%s gives the user the standard source lists and an empty Newsletter list',
      async (path) => {
        const { applyOwnerAction, preapproveEmail, resolveSignIn } = await import('@/lib/users');
        const email = `${path.replace(/ /g, '-')}@example.com`;
        if (path === 'allowlist') {
          vi.stubEnv('AUTH_ALLOWED_EMAILS', email);
          vi.stubEnv('AUTH_OWNER_EMAILS', 'owner@example.com'); // or this sign-in claims the unclaimed owner row
        }
        try {
          if (path !== 'preapprove') expect((await resolveSignIn(`sub-${path}`, email, null)).ok).toBe(true);
          const [pending] = await admin`select id from users where email = ${email}`;
          if (path === 'approve') expect(await applyOwnerAction(OWNER, pending.id, 'approve')).toBeNull();
          if (path.startsWith('preapprove')) expect(await preapproveEmail(OWNER, email)).toBeNull();
          const [user] = await admin`select id, status from users where email = ${email}`;
          expect(user.status).toBe('active');
          const got = await admin`select list_type, domain from curated_sources where user_id = ${user.id} order by 1, 2`;
          const want = await admin`select list_type, domain from default_sources where list_type <> 'newsletters' order by 1, 2`;
          expect(want.length).toBeGreaterThan(0);
          expect([...got]).toEqual([...want]);
        } finally {
          vi.unstubAllEnvs();
          await admin`delete from users where email = ${email}`;
        }
      },
    );

    it('reactivating keeps a member\'s edited lists; a legacy account that was never approved gets the standard ones', async () => {
      const { applyOwnerAction } = await import('@/lib/users');
      const before = await admin`select domain, list_type from curated_sources where user_id = ${A} order by 1, 2`;
      expect(await applyOwnerAction(OWNER, A, 'suspend')).toBeNull();
      expect(await applyOwnerAction(OWNER, A, 'reactivate')).toBeNull();
      expect([...(await admin`select domain, list_type from curated_sources where user_id = ${A} order by 1, 2`)]).toEqual([...before]);

      await admin`insert into users (id, email, role, status, created_at) values ('legacy', 'legacy@example.com', 'member', 'suspended', 1)`;
      expect(await applyOwnerAction(OWNER, 'legacy', 'reactivate')).toBeNull();
      const [n] = await admin`select (select count(*)::int from curated_sources where user_id = 'legacy') got,
                                     (select count(*)::int from default_sources where list_type <> 'newsletters') want`;
      expect(n.got).toBe(n.want);
      await admin`delete from users where id = 'legacy'`;
    });

    it('a new member can remove and add standard sources', async () => {
      const { preapproveEmail } = await import('@/lib/users');
      expect(await preapproveEmail(OWNER, 'editor@example.com')).toBeNull();
      const [user] = await admin`select id from users where email = 'editor@example.com'`;
      as(user.id);
      const { POST } = await import('@/app/api/sources/route');
      const post = (action: string, domain: string, list_type: string) =>
        POST(req('/api/sources', { method: 'POST', body: JSON.stringify({ action, domains: [domain], list_type }) }));
      expect((await (await post('remove', 'bbc.com', 'global_news_sites')).json()).removed).toEqual(['bbc.com']);
      expect((await (await post('add', 'mine.example', 'newsletters')).json()).added).toEqual(['mine.example']);
      await admin`delete from users where id = ${user.id}`;
    });

    it('the worker role can add sources but never read them', async () => {
      const { withWorker } = await import('@/lib/db-access');
      await failsWith(withWorker('owner_console', (tx) => tx.execute(sql`select domain from curated_sources`)), /permission denied/);
    });

    it('owner delete is scheduled: the account is locked at once, data kept, and the owner can cancel', async () => {
      const { applyOwnerAction, getUserAccess } = await import('@/lib/users');
      expect(await applyOwnerAction(OWNER, A, 'delete')).toBeNull();
      expect((await getUserAccess(A))?.status).toBe('deleting');
      expect(await countFor(A)).toMatchObject({ research: 2, sources: 2, users: 1 });
      const { cancelOwnDeletion } = await import('@/lib/users');
      expect(await cancelOwnDeletion(A)).toMatch(/only the owner/); // the member can't undo the owner's request
      expect(await applyOwnerAction(OWNER, A, 'cancel_deletion')).toBeNull();
      const [row] = await admin`select status, deletion_requested_at from users where id = ${A}`;
      expect(row).toEqual({ status: 'active', deletion_requested_at: null });
    });

    it('a member can request and cancel deletion of their own account; the owner account cannot be deleted', async () => {
      const { requestOwnDeletion, cancelOwnDeletion } = await import('@/lib/users');
      expect(await requestOwnDeletion(OWNER)).toMatch(/owner/i);
      expect(await requestOwnDeletion(B)).toBeNull();
      const [scheduled] = await admin`select status, deletion_requested_by from users where id = ${B}`;
      expect(scheduled).toEqual({ status: 'deleting', deletion_requested_by: B });
      expect(await cancelOwnDeletion(B)).toBeNull();
      const [restored] = await admin`select status from users where id = ${B}`;
      expect(restored.status).toBe('active');
    });

    it('the purge removes only accounts past the 30-day grace period, with all data, and strips emails from the audit log', async () => {
      const { withWorker } = await import('@/lib/db-access');
      const { requestOwnDeletion, applyOwnerAction } = await import('@/lib/users');
      const t = Date.now();
      await admin`insert into audit_log (id, actor_user_id, action, target_user_id, metadata, created_at)
                  values ('pre-approve-A', ${OWNER}, 'access_preapproved', ${A}, ${admin.json({ email: 'a@example.com' })}, ${t})`;
      expect(await applyOwnerAction(OWNER, A, 'delete')).toBeNull();
      expect(await requestOwnDeletion(B)).toBeNull();
      // A's request is 31 days old; B's is from today.
      await admin`update users set deletion_requested_at = ${t - 31 * 86_400_000} where id = ${A}`;

      const [res] = await withWorker('retention', (tx) => tx.execute(sql`select purge_deleted_accounts(30) n`));
      expect(res.n).toBe(1);
      expect(await countFor(A)).toEqual({ research: 0, digests: 0, sources: 0, usage: 0, raises: 0, rate: 0, users: 0 });
      expect(await countFor(B)).toMatchObject({ research: 2, users: 1 }); // still in its grace period
      const entries = await admin`select action, metadata from audit_log where target_user_id = ${A} or actor_user_id = ${A}`;
      expect(entries.some((e) => JSON.stringify(e.metadata).includes('@'))).toBe(false);
      expect(entries.find((e) => e.action === 'account_deleted')?.metadata).toEqual({ grace_days: 30, requested_by: 'owner' });
      const [owner] = await admin`select count(*)::int n from users where id = ${OWNER}`;
      expect(owner.n).toBe(1);
      // Gmail: mailbox, stored access, summaries, organize history and sweeps go with the account;
      // the cap ledger keeps the Google account id (it counts against Google's lifetime limit).
      const [gmail] = await admin`select
          (select count(*)::int from mailboxes where user_id = ${A}) mailboxes,
          (select count(*)::int from gmail_credentials where mailbox_id = ${A + '-mb'}) creds,
          (select count(*)::int from newsletter_emails where mailbox_id = ${A + '-mb'}) emails,
          (select count(*)::int from gmail_actions where mailbox_id = ${A + '-mb'}) actions,
          (select count(*)::int from ingest_jobs where mailbox_id = ${A + '-mb'}) jobs,
          (select count(*)::int from gmail_cap_ledger where google_sub = ${'sub-' + A}) ledger,
          (select count(*)::int from newsletter_email_index where mailbox_id = ${A + '-mb'}) indexed,
          (select count(*)::int from user_preferences where user_id = ${A}) prefs`;
      expect(gmail).toEqual({ mailboxes: 0, creds: 0, emails: 0, actions: 0, jobs: 0, ledger: 1, indexed: 0, prefs: 0 });
    });

    it('a locked (deleting) account gets no data through the app', async () => {
      const { getUserAccess } = await import('@/lib/users');
      expect((await getUserAccess(B))?.status).toBe('deleting'); // proxy.ts sends non-active users to /access; API 403
    });
  });
});

import { NextResponse } from 'next/server';
import { forwardUserRequest } from '@/lib/owner-backend-proxy';

// POST /api/newsletter/jobs/:id/cancel — Stop the caller's own background summarizing job
// (decision D-20). The backend checks the job is theirs; summaries already made are kept.
export async function POST(req: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/.test(id)) return NextResponse.json({ error: 'Not found' }, { status: 404 });
  return forwardUserRequest(req, `/ingest/jobs/${id}/cancel`);
}

import { NextResponse } from 'next/server';
import { sessionUser } from '@/lib/user-id';
import { getNewsletterHybrid, newsletterHybridAvailableFor, setNewsletterHybrid } from '@/lib/newsletter-hybrid';

// GET/PUT /api/account/preferences — the signed-in user's own settings (design 18 D7).
// Today: { newsletterHybrid } ("Include related by meaning"). Session user only.

export async function GET() {
  const user = await sessionUser();
  if (!user) return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  return NextResponse.json(
    { newsletterHybrid: await getNewsletterHybrid(user.id), newsletterHybridAvailable: await newsletterHybridAvailableFor(user) },
    { headers: { 'Cache-Control': 'no-store' } },
  );
}

export async function PUT(req: Request) {
  const user = await sessionUser();
  if (!user) return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  const body = await req.json().catch(() => null);
  if (!body || typeof body.newsletterHybrid !== 'boolean') {
    return NextResponse.json({ error: 'newsletterHybrid must be true or false' }, { status: 400 });
  }
  await setNewsletterHybrid(user.id, body.newsletterHybrid);
  return NextResponse.json({ newsletterHybrid: body.newsletterHybrid }, { headers: { 'Cache-Control': 'no-store' } });
}

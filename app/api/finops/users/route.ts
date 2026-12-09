import { NextResponse } from 'next/server';
import { finopsUsers } from '@/lib/finops-users';
import { isOwner, sessionUser } from '@/lib/user-id';

// /finops "All users" (decision D-31): owner only; anyone else gets 404 so the route isn't revealed.
export async function GET() {
  if (!isOwner(await sessionUser())) return NextResponse.json({ error: 'Not found' }, { status: 404 });
  return NextResponse.json(await finopsUsers(), { headers: { 'Cache-Control': 'private, no-store' } });
}

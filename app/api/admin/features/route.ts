import { NextResponse } from 'next/server';
import { isOwner, sessionUser } from '@/lib/user-id';
import { ACCESS_LEVELS, FEATURE_KEYS, getFeatureAccess, setFeatureAccess, type AccessLevel, type FeatureKey } from '@/lib/feature-access';

// Owner only: who may use voice input and hybrid Newsletter search (decision D-17).
// GET → { levels, serverEnabled, updatedBy, updatedAt }
// PUT { feature: 'voice_input'|'newsletter_hybrid', level: 'off'|'owner'|'all' } → same shape

export async function GET() {
  if (!isOwner(await sessionUser())) return NextResponse.json({ error: 'Owner only' }, { status: 403 });
  return NextResponse.json(await getFeatureAccess(), { headers: { 'Cache-Control': 'no-store' } });
}

export async function PUT(req: Request) {
  const user = await sessionUser();
  if (!user || !isOwner(user)) return NextResponse.json({ error: 'Owner only' }, { status: 403 });
  const body = await req.json().catch(() => ({}));
  if (!FEATURE_KEYS.includes(body.feature) || !ACCESS_LEVELS.includes(body.level)) {
    return NextResponse.json({ error: 'feature and level are required' }, { status: 400 });
  }
  const access = await setFeatureAccess(user, body.feature as FeatureKey, body.level as AccessLevel);
  return NextResponse.json(access, { headers: { 'Cache-Control': 'no-store' } });
}

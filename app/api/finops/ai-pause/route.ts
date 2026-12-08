import { NextResponse } from 'next/server';
import { aiPauseState, setAiPause } from '@/lib/ai-pause';
import { isOwner, sessionUser } from '@/lib/user-id';

// AI spend pause (decision D-26), owner only; anyone else gets 404 so the route isn't revealed.
// GET state · PUT { action: 'pause' | 'resume' }.
const NO_STORE = { 'Cache-Control': 'private, no-store' };

export async function GET() {
  if (!isOwner(await sessionUser())) return NextResponse.json({ error: 'Not found' }, { status: 404 });
  return NextResponse.json(await aiPauseState(), { headers: NO_STORE });
}

export async function PUT(req: Request) {
  const user = await sessionUser();
  if (!user || !isOwner(user)) return NextResponse.json({ error: 'Not found' }, { status: 404 });
  const body = (await req.json().catch(() => ({}))) as { action?: unknown };
  if (body.action !== 'pause' && body.action !== 'resume') {
    return NextResponse.json({ error: "action must be 'pause' or 'resume'" }, { status: 400 });
  }
  return NextResponse.json(await setAiPause(user, body.action), { headers: NO_STORE });
}

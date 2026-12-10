import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning, module="websockets")
warnings.filterwarnings("ignore", category=DeprecationWarning, module="uvicorn")

import asyncio
import contextlib
import json
import sys
import os
import re

# Ensure project root is on the path so relative imports work
sys.path.insert(0, os.path.dirname(__file__))

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.middleware.cors import CORSMiddleware

from tools.news_tools import register_tools
from services.usage import start_tracking
from services.user_assertion import AssertedUser, AssertionError_, from_request


def requires_user(owner_only: bool = False):
    """Endpoint decorator: verify the signed user assertion (design 14 §5.3) and
    pass the user to the handler. Identity never comes from the request body."""
    def deco(handler):
        async def endpoint(request: Request) -> Response:
            try:
                user = from_request(request)
            except AssertionError_ as e:
                return JSONResponse({'error': str(e)}, status_code=401)
            if owner_only and not user.is_owner:
                return JSONResponse({'error': 'owner only'}, status_code=403)
            return await handler(request, user)
        return endpoint
    return deco


# ── FastMCP app (loaded on the first /mcp request) ───────────────────────────
class LazyMCP:
    """ASGI app for /mcp that imports FastMCP on first use (decision D-33).

    Importing fastmcp took ~13 s of a ~19 s Cloud Run cold start, and nothing but operators calls /mcp, so every other
    route no longer waits for it. The MCP session manager (its lifespan) runs in one background task for the life of
    the process, started on the first MCP request and stopped on shutdown.
    """

    def __init__(self) -> None:
        self._app = None
        self._lock = asyncio.Lock()
        self._stop: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

    async def _run(self, app, ready: asyncio.Event) -> None:
        async with app.lifespan(app):
            ready.set()
            await self._stop.wait()

    async def load(self):
        async with self._lock:
            if self._app is None:
                from fastmcp import FastMCP

                mcp = FastMCP("News Intelligence Hub")
                register_tools(mcp)
                app = mcp.http_app(path='/mcp')
                self._stop, ready = asyncio.Event(), asyncio.Event()
                self._task = asyncio.create_task(self._run(app, ready))
                waiter = asyncio.create_task(ready.wait())
                await asyncio.wait({waiter, self._task}, return_when=asyncio.FIRST_COMPLETED)
                if not ready.is_set():  # the session manager failed to start: raise its error
                    waiter.cancel()
                    await self._task
                self._app = app
        return self._app

    async def aclose(self) -> None:
        if self._task:
            self._stop.set()
            await self._task

    async def __call__(self, scope, receive, send):
        app = await self.load()
        await app(scope, receive, send)


mcp = LazyMCP()


# ── Streaming /digest endpoint ────────────────────────────────────────────────
@requires_user()
async def digest_endpoint(request: Request, user: AssertedUser) -> Response:
    """SSE streaming endpoint for the Next.js UI.
    POST /digest { mode, time_range, region?, custom_domains? }
    Streams: searching / results / digest / done / error events.
    """
    try:
        body = await request.json()
    except Exception:
        return Response('{"error":"invalid json"}', status_code=400, media_type='application/json')

    mode = body.get('mode', 'general')
    # D-26: AI spend paused (owner switch or this month's limit): refuse before any paid call, and count it.
    from services import ai_pause
    if reason := await ai_pause.paused_reason():
        await ai_pause.record_skip(f'{mode} run')
        return JSONResponse({'error': 'ai_paused', 'reason': reason, 'message': ai_pause.PAUSED_MESSAGE[reason]},
                            status_code=503)
    mailbox = None
    if mode == 'newsletter':  # the requesting user's own connected Gmail (Phase C)
        from services.mailboxes import MailboxError, require_active
        try:
            mailbox = await require_active(user.id)
        except MailboxError as e:
            return JSONResponse({'error': str(e), 'code': e.code}, status_code=e.http_status)
    time_range = body.get('time_range', 'today')
    region = body.get('region') or None
    custom_domains = body.get('custom_domains') or None
    question = body.get('question') or None
    conversation_history = body.get('conversation_history') or None
    tz_name = body.get('timezone') or 'UTC'

    # Newsletter-specific params (only used when mode == 'newsletter')
    newsletter_senders   = [s.strip() for s in (body.get('newsletter_senders') or '').split(',') if s.strip()]
    newsletter_subject   = body.get('newsletter_subject_kw') or None
    newsletter_by_source = bool(body.get('newsletter_by_source', False))
    # D-20: 'ask' (the panel can show the catch-up question) | 'background' | 'newest'; missing = 'background',
    # so a client that doesn't know the question keeps today's behaviour.
    newsletter_catchup = body.get('newsletter_catchup') if body.get('newsletter_catchup') in ('ask', 'background', 'newest') else 'background'
    # Design 18: the user's toggle (sent by the app) AND the backend's own switch and rollout scope.
    from services.newsletter_index import hybrid_enabled
    newsletter_hybrid = bool(body.get('newsletter_hybrid', False)) and await hybrid_enabled(user.role)
    # Custom date range (only used when time_range == 'custom')
    start_date = body.get('start_date') or None
    end_date   = body.get('end_date') or None
    # From the signed assertion only: whose source lists to search and who is
    # charged for a newsletter background job.
    requested_by = user.id

    async def event_stream():
        # Events are pushed onto a queue by the pipeline (running as a
        # background task) and drained here in real time, so the client sees
        # incremental progress instead of one burst after the entire fetch/
        # cluster/summarize pipeline finishes. The previous implementation
        # buffered every event into a list and only yielded after `await
        # run_gmail_digest(...)` fully returned — for a large digest (a
        # month range, many senders) that meant zero bytes reached the
        # client for minutes, risking proxy/serverless idle-timeout kills.
        queue: asyncio.Queue[dict | None] = asyncio.Queue()

        async def emit(event: dict):
            await queue.put(event)

        async def run_pipeline():
            # Costs reported by OpenRouter/Exa during this run stream to the
            # client as cumulative 'usage' events (services/usage.py).
            start_tracking(emit)
            try:
                if mode == 'newsletter':
                    from services.gmail_service import run_gmail_digest
                    digest = await run_gmail_digest(
                        time_range=time_range,
                        senders=newsletter_senders or None,
                        subject_kw=newsletter_subject,
                        by_source=newsletter_by_source,
                        emit_event=emit,
                        tz_name=tz_name,
                        start_date=start_date,
                        end_date=end_date,
                        requested_by=requested_by,
                        mailbox=mailbox,
                        hybrid=newsletter_hybrid,
                        understand_from=True,
                        show_below_cutoff=user.role == 'owner',  # D-23
                        catchup=newsletter_catchup,
                    )
                else:
                    from services.openrouter import run_news_agent
                    digest = await run_news_agent(
                        mode=mode,
                        time_range=time_range,
                        region=region,
                        custom_domains=custom_domains,
                        question=question,
                        conversation_history=conversation_history,
                        emit_event=emit,
                        tz_name=tz_name,
                        user_id=requested_by,
                    )
                if digest is not None:  # None: newsletter summarizing handed to the background job
                    await queue.put({'type': 'digest', **digest.model_dump()})
                await queue.put({'type': 'done'})
            except Exception as e:
                print(f'[digest] failed ({type(e).__name__}: {e})')  # was only sent to the browser
                await queue.put({'type': 'error', 'message': str(e)})
            finally:
                await queue.put(None)  # sentinel — end of stream

        task = asyncio.create_task(run_pipeline())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield f'data: {json.dumps(event)}\n\n'
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_stream(),
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        },
    )



# ── Gmail endpoints (Phase C: each user's own mailbox) ────────────────────────
# All Gmail writes go through services/gmail_organizer.py. The backend is private
# (Cloud Run IAM); the Next.js /api/gmail routes are the only callers. The user
# (whose mailbox) and the actor come from the signed assertion only.
async def _gmail_json(handler):
    from services.gmail_organizer import GmailGuardError
    from services.mailboxes import MailboxError
    try:
        return JSONResponse(await handler())
    except GmailGuardError as e:
        return JSONResponse({'error': str(e)}, status_code=400)
    except MailboxError as e:
        return JSONResponse({'error': str(e), 'code': e.code}, status_code=e.http_status)
    except Exception as e:
        from services.gmail_service import describe_gmail_error
        return JSONResponse({'error': describe_gmail_error(e)}, status_code=502)


async def _user_gmail(user: AssertedUser):
    from services.mailboxes import gmail_service, require_active
    mailbox = await require_active(user.id)
    return mailbox, await gmail_service(mailbox)


@requires_user()
async def gmail_labels_endpoint(request: Request, user: AssertedUser) -> Response:
    from services.gmail_organizer import list_user_labels

    async def run():
        _, service = await _user_gmail(user)
        return {'labels': await asyncio.to_thread(list_user_labels, service)}
    return await _gmail_json(run)


@requires_user()
async def gmail_actions_endpoint(request: Request, user: AssertedUser) -> Response:
    from services.gmail_organizer import list_actions
    from services.mailboxes import require_active
    limit = min(int(request.query_params.get('limit', '20')), 100)

    async def run():
        return {'actions': await list_actions(await require_active(user.id), limit)}
    return await _gmail_json(run)


@requires_user()
async def gmail_apply_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST {kind: 'move'|'label'|'organize', groups: [{label, message_ids}], move: bool, confirm_bulk?: bool}"""
    from services.gmail_organizer import apply_groups
    body = await request.json()

    async def run():
        groups = [
            {'label': g['label'], 'message_ids': [m for m in g.get('message_ids', []) if isinstance(m, str) and m]}
            for g in body.get('groups', []) if g.get('label')
        ]
        groups = [g for g in groups if g['message_ids']]
        mailbox, service = await _user_gmail(user)
        return await apply_groups(
            service, mailbox, body.get('kind', 'label'), user.email, groups,
            move=bool(body.get('move')), confirm_bulk=bool(body.get('confirm_bulk')),
        )
    return await _gmail_json(run)


@requires_user()
async def gmail_undo_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST {action_id}"""
    from services.gmail_organizer import undo_action
    body = await request.json()

    async def run():
        mailbox, service = await _user_gmail(user)
        return await undo_action(service, mailbox, body.get('action_id', ''), user.email)
    return await _gmail_json(run)


@requires_user()
async def gmail_connect_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST {refresh_token, google_sub, email, scopes: [..], client_id} — from the app's
    OAuth callback (app/api/gmail/oauth/callback) only. The mailbox is the asserted user's."""
    from services.mailboxes import connect
    body = await request.json()

    async def run():
        mailbox = await connect(
            user.id, str(body.get('google_sub') or ''), str(body.get('email') or ''),
            str(body.get('refresh_token') or ''), [str(x) for x in body.get('scopes') or []],
            str(body.get('client_id') or ''),
        )
        return {'mailbox': {'id': mailbox.id, 'email': mailbox.email, 'status': mailbox.status}}
    return await _gmail_json(run)


@requires_user()
async def gmail_disconnect_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST — revoke at Google and delete the stored access and email summaries (D4)."""
    from services.mailboxes import disconnect

    async def run():
        return {'disconnected': await disconnect(user.id, user.id)}
    return await _gmail_json(run)


# ── Newsletter background summarizing (services/ingest.py) ──
# Status: the user's own mailbox (owner: plus app-wide figures). The global
# pause switch and "check now" are owner-only.
@requires_user()
async def ingest_status_endpoint(request: Request, user: AssertedUser) -> Response:
    from services import ingest
    from services.mailboxes import require_active

    from services.mailboxes import MailboxError

    async def run():
        try:
            mailbox = await require_active(user.id)
        except MailboxError:
            if not user.is_owner:
                raise
            mailbox = None  # the owner's global controls work without a mailbox
        return await ingest.status(mailbox, include_app=user.is_owner)
    return await _gmail_json(run)


@requires_user(owner_only=True)
async def ingest_settings_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST {enabled: bool}"""
    from services import ingest
    body = await request.json()
    if not isinstance(body.get('enabled'), bool):
        return JSONResponse({'error': 'enabled must be true or false'}, status_code=400)
    await ingest.set_enabled(body['enabled'], user.email)
    return await ingest_status_endpoint(request)


@requires_user()
async def finops_summary_endpoint(request: Request, user: AssertedUser) -> Response:
    """GET /finops/summary[?refresh=1] — owner only; anyone else gets 404 (design 16 §4A)."""
    from services import finops_summary
    if not user.is_owner:
        return JSONResponse({'error': 'Not found'}, status_code=404)
    try:
        data = await finops_summary.summary(refresh=request.query_params.get('refresh') == '1')
    except finops_summary.FinopsUnavailable as e:
        return JSONResponse({'error': str(e)}, status_code=503)
    return JSONResponse(data, headers={'Cache-Control': 'private, no-store'})


@requires_user(owner_only=True)
async def ingest_run_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST — start a sweep of every mailbox now instead of waiting for the next slot."""
    from services import ingest
    if not (await ingest.get_settings())['enabled']:
        return JSONResponse({'error': 'Background summarizing is paused; turn it on first'}, status_code=409)
    try:
        await ingest.start_execution(sweep=True)
    except Exception as e:
        return JSONResponse({'error': f'Could not start the job: {e}'}, status_code=502)
    print(f'[ingest] sweep started now by {user.email}')
    return JSONResponse({'ok': True})


@requires_user()
async def ingest_cancel_endpoint(request: Request, user: AssertedUser) -> Response:
    """POST — Stop the caller's own background summarizing job (decision D-20)."""
    from services import ingest
    job_id = request.path_params['job_id']
    if not re.fullmatch(r'[0-9a-f-]{36}', job_id):
        return JSONResponse({'error': 'Not found'}, status_code=404)
    cancelled = await ingest.cancel_job(job_id, user.id)
    print(f'[ingest] job {job_id} stop requested by {user.id}: {"cancelled" if cancelled else "not running"}')
    return JSONResponse({'cancelled': cancelled})


# ── Mount everything on a single Starlette app ───────────────────────────────
def create_app():
    routes = [
        Route('/digest', endpoint=digest_endpoint, methods=['POST']),
        Route('/gmail/labels', endpoint=gmail_labels_endpoint, methods=['GET']),
        Route('/gmail/actions', endpoint=gmail_actions_endpoint, methods=['GET']),
        Route('/gmail/apply', endpoint=gmail_apply_endpoint, methods=['POST']),
        Route('/gmail/undo', endpoint=gmail_undo_endpoint, methods=['POST']),
        Route('/gmail/mailbox', endpoint=gmail_connect_endpoint, methods=['POST']),
        Route('/gmail/mailbox/disconnect', endpoint=gmail_disconnect_endpoint, methods=['POST']),
        Route('/ingest/status', endpoint=ingest_status_endpoint, methods=['GET']),
        Route('/ingest/settings', endpoint=ingest_settings_endpoint, methods=['POST']),
        Route('/ingest/run', endpoint=ingest_run_endpoint, methods=['POST']),
        Route('/ingest/jobs/{job_id}/cancel', endpoint=ingest_cancel_endpoint, methods=['POST']),
        Route('/finops/summary', endpoint=finops_summary_endpoint, methods=['GET']),
    ]

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await mcp.aclose()  # stops the MCP session manager if /mcp was used

    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['*'],
        allow_methods=['*'],
        allow_headers=['*'],
    )

    # Mount MCP app (FastMCP is imported on the first /mcp request)
    app.mount('/mcp', mcp)
    return app


app = create_app()

if __name__ == '__main__':
    import uvicorn
    # 8010 locally (8000 is often taken, e.g. by cortex-drive); Cloud Run sets PORT.
    port = int(os.getenv('PORT', '8010'))
    uvicorn.run('main:app', host='0.0.0.0', port=port, reload=False)

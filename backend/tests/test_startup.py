"""Cold start (decision D-33): heavy libraries load on first use, not at startup; /mcp still works when first called.

Importing fastmcp (~13 s) and exa_py/openai (~5 s) made a Cloud Run cold start take 13-22 s. No database, Exa or LLM.

Run locally:  cd backend && uv run python -m unittest tests.test_startup -v
"""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import unittest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

HEAVY = ('fastmcp', 'exa_py', 'openai')
MCP_HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


class StartupImports(unittest.TestCase):
    def test_importing_the_app_does_not_load_heavy_libraries(self):
        # A fresh interpreter, so other tests' imports don't count.
        code = f'import main, sys; print([m for m in {HEAVY!r} if m in sys.modules])'
        out = subprocess.run([sys.executable, '-c', code], cwd=BACKEND, capture_output=True, text=True,
                             env={**os.environ, 'PYTHONPATH': str(BACKEND)}, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        self.assertEqual(out.stdout.strip().splitlines()[-1], '[]')


class LazyMcpEndpoint(unittest.TestCase):
    def test_first_mcp_request_loads_the_server_and_lists_the_tools(self):
        import httpx
        import main

        async def run():
            async with main.app.router.lifespan_context(main.app):
                transport = httpx.ASGITransport(app=main.app)
                async with httpx.AsyncClient(transport=transport, base_url='http://test') as c:
                    init = await c.post('/mcp/mcp', headers=MCP_HEADERS, json={
                        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                        'params': {'protocolVersion': '2025-03-26', 'capabilities': {},
                                   'clientInfo': {'name': 'test', 'version': '1'}}})
                    self.assertEqual(init.status_code, 200, init.text[:300])
                    headers = dict(MCP_HEADERS)
                    if sid := init.headers.get('mcp-session-id'):
                        headers['mcp-session-id'] = sid
                    await c.post('/mcp/mcp', headers=headers, json={'jsonrpc': '2.0', 'method': 'notifications/initialized'})
                    tools = await c.post('/mcp/mcp', headers=headers,
                                         json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
                    data = json.loads(tools.text.split('data: ', 1)[1].splitlines()[0])
                    return sorted(t['name'] for t in data['result']['tools'])

        self.assertEqual(asyncio.run(run()), sorted([
            'news_search_general', 'news_search_region', 'news_search_curated', 'news_search_research',
            'list_sources', 'get_news_digest']))


if __name__ == '__main__':
    unittest.main()

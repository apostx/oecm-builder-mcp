"""Integration with the official Python MCP SDK (legacy handshake)."""

import asyncio
import os
from importlib.metadata import version, PackageNotFoundError
from contextlib import AsyncExitStack
from pathlib import Path
import sys
import tempfile
import unittest

try:
    if not version("mcp").startswith("1."):
        raise ImportError("Legacy SDK client test requires mcp 1.x")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except (ImportError, PackageNotFoundError):
    ClientSession = None


@unittest.skipUnless(ClientSession, "Install mcp==1.29.0 to exercise the legacy SDK")
class LegacySDKIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_shared_database_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            params = StdioServerParameters(
                command=os.environ.get("OECM_BUILDER_SERVER_PYTHON", sys.executable),
                args=["-m", "oecm_builder", "--db", str(Path(tmp) / "shared.sqlite")],
            )

            async def connect(stack):
                read, write = await stack.enter_async_context(stdio_client(params))
                client = await stack.enter_async_context(ClientSession(read, write))
                info = await client.initialize()
                self.assertEqual(info.protocolVersion, "2025-11-25")
                return client

            async def call(client, name, args):
                result = await client.call_tool(name, arguments=args)
                self.assertFalse(result.isError, str(result.content))
                return result.structuredContent

            def checkpoint(actor):
                return {
                    "actor": actor,
                    "request_id": actor + "-request",
                    "id": actor + "-checkpoint",
                    "kind": "checkpoint",
                    "scope": actor,
                    "status": "open",
                    "data": {"next": "resume"},
                    "expected_revision": 0,
                }

            async with AsyncExitStack() as stack:
                a = await connect(stack)
                b = await connect(stack)
                self.assertIn(
                    "patch_model", {t.name for t in (await a.list_tools()).tools}
                )
                resources = (await a.list_resources()).resources
                skill = next(r for r in resources if r.name == "explanation-planning")
                content = await a.read_resource(skill.uri)
                self.assertIn("explanation-planning", content.contents[0].text)
                await asyncio.gather(
                    call(a, "put_record", checkpoint("a")),
                    call(b, "put_record", checkpoint("b")),
                )
                for client in (a, b):
                    self.assertEqual(
                        len((await call(client, "list_records", {}))["records"]), 2
                    )
                patch = {
                    "actor": "a",
                    "request_id": "patch-a",
                    "expected_revision": 0,
                    "reason": "SDK test",
                    "operations": [{"op": "add", "path": "/name", "value": "Project"}],
                }
                first = await call(a, "patch_model", patch)
                self.assertEqual(first, await call(b, "patch_model", patch))
                stale = await b.call_tool(
                    "patch_model", arguments={**patch, "request_id": "patch-b"}
                )
                self.assertTrue(stale.isError)
            async with AsyncExitStack() as stack:
                restarted = await connect(stack)
                self.assertEqual(
                    (await call(restarted, "read_model", {}))["value"]["name"],
                    "Project",
                )
                self.assertEqual(
                    (await call(restarted, "get_record", {"id": "b-checkpoint"}))[
                        "data"
                    ],
                    {"next": "resume"},
                )

"""Official MCP SDK transport, keeping the existing tool and skill contracts.

The pinned SDK supports both protocol eras. The two Skills extension methods
are registered through its public extension hooks until its packaged Skills
adapter is available. The catalog itself remains the verified local snapshot.
"""
import asyncio
import os

from .server import INFO, INSTRUCTIONS, MODERN, TOOLS


def serve_sdk(builder):
    # This local tool must not export tracing data, even if an inherited
    # environment is configured for OpenTelemetry.
    os.environ["OTEL_SDK_DISABLED"] = "true"
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.shared.exceptions import MCPError
    from mcp import types

    cache = {"ttlMs": 0, "cacheScope": "private"}

    async def list_tools(ctx, params):
        return types.ListToolsResult.model_validate({"tools": list(TOOLS.values()), **cache})

    async def call_tool(ctx, params):
        # Keep schema validation, bounded outputs and recoverable errors in one
        # place. No asyncio thread offloading: SQLite owns this connection on
        # this thread, and independent stdio processes provide concurrency.
        result = builder.dispatch_method("tools/call", {
            "name": params.name, "arguments": params.arguments or {}
        })
        return types.CallToolResult.model_validate(result)

    async def list_resources(ctx, params):
        return types.ListResourcesResult.model_validate({
            "resources": builder.skills.list_resources(), **cache
        })

    async def list_templates(ctx, params):
        return types.ListResourceTemplatesResult.model_validate({"resourceTemplates": [], **cache})

    async def read_resource(ctx, params):
        uri = str(params.uri)
        if uri not in builder.skills.files:
            raise MCPError(code=-32602, message="Unknown resource")
        return types.ReadResourceResult.model_validate({
            "contents": [builder.skills.files[uri]], **cache
        })

    class SkillParams(types.RequestParams):
        uri: str

    async def list_skills(ctx, params):
        return {"skills": list(builder.skills.entries.values()),
                **(cache if ctx.protocol_version == MODERN else {})}

    async def get_skill(ctx, params):
        if params.uri not in builder.skills.entries:
            raise MCPError(code=-32602, message="Unknown skill")
        return {"skill": builder.skills.entries[params.uri],
                **(cache if ctx.protocol_version == MODERN else {})}

    server = Server(
        INFO["name"], version=INFO["version"], instructions=INSTRUCTIONS,
        on_list_tools=list_tools, on_call_tool=call_tool,
        on_list_resources=list_resources, on_read_resource=read_resource,
        on_list_resource_templates=list_templates,
    )
    server.extensions["io.modelcontextprotocol/skills"] = {}
    server.add_request_handler("skills/list", types.PaginatedRequestParams, list_skills)
    server.add_request_handler("skills/get", SkillParams, get_skill)

    async def run():
        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())

    asyncio.run(run())

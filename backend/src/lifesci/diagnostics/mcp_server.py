"""Stateless MCP Streamable HTTP transport for scoped diagnostic tools."""
from typing import Annotated, Any, Literal

from fastapi import Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from ..ids import canonical_json
from ..store import ConflictError, NotFoundError
from .contracts import OutcomeInput, PacketQuery
from .ingestion import BatchIntake, Contract

REVISION = "2025-06-18"
TOOLS = {
    "run_gmp_triage": (BatchIntake, "Produce an immutable evidence packet from scoped assay and equipment records."),
    "get_evidence_packet": (PacketQuery, "Read an existing evidence packet within the delegated scope."),
    "log_physical_check_outcome": (OutcomeInput, "Record a physical-check observation for subsequent QA review."),
}


class RPCRequest(Contract):
    jsonrpc: Literal["2.0"]
    id: int | str | None = None
    method: Annotated[str, Field(min_length=1, max_length=100)]
    params: dict[str, Any] = Field(default_factory=dict)


def install_mcp(app, service):
    @app.api_route("/v1/diagnostics/mcp", methods=["GET", "DELETE"], include_in_schema=False)
    def stream_unavailable():
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.post("/v1/diagnostics/mcp")
    async def dispatch(request: Request, authorization: str | None = Header(default=None),
                       mcp_protocol_version: str | None = Header(default=None)):
        # The endpoint is intended for server/desktop clients. Browsers have the session-authenticated REST surface.
        if request.headers.get("origin"):
            raise HTTPException(403, "browser origins cannot call the tool server")
        if mcp_protocol_version not in {None, REVISION}:
            raise HTTPException(400, "unsupported MCP protocol version")
        ctx, granted_scope, can_log = await run_in_threadpool(service.authenticate_tool, authorization)
        try:
            data = await request.json()
            message = RPCRequest.model_validate(data)
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid MCP request"}}, status_code=400)

        def reply(result):
            return {"jsonrpc": "2.0", "id": message.id, "result": result}

        def err(code, description):
            return {"jsonrpc": "2.0", "id": message.id, "error": {"code": code, "message": description}}

        if message.id is None:
            return Response(status_code=202)
        if message.method == "initialize":
            return reply({"protocolVersion": REVISION, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "sievance-diagnostics", "version": "1.0.0"}})
        if message.method == "ping":
            return reply({})
        if message.method == "tools/list":
            return reply({"tools": [{"name": name, "description": description, "inputSchema": shape.model_json_schema(),
                                     "annotations": {"readOnlyHint": name == "get_evidence_packet", "destructiveHint": False}}
                                    for name, (shape, description) in TOOLS.items()
                                    if name != "log_physical_check_outcome" or can_log]})
        if message.method != "tools/call":
            return err(-32601, "Unknown MCP method")
        name = message.params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return err(-32602, "Unknown diagnostic tool")
        try:
            body = TOOLS[name][0].model_validate(message.params.get("arguments"))
        except ValidationError:
            return err(-32602, "Arguments do not match the diagnostic contract")
        if body.scope != granted_scope or (name == "log_physical_check_outcome" and not can_log):
            raise HTTPException(403, "tool request exceeds delegated scope")

        def run():
            if name == "run_gmp_triage":
                return service.run(ctx, body).model_dump(mode="json")
            if name == "get_evidence_packet":
                return service.read(ctx, body.scope, body.packet_id).model_dump(mode="json")
            return service.log_outcome(ctx, body)

        try:
            result = await run_in_threadpool(run)
        except (ValueError, NotFoundError, ConflictError) as exc:
            return reply({"isError": True, "content": [{"type": "text", "text": str(exc)}]})
        return reply({"structuredContent": result, "content": [{"type": "text", "text": canonical_json(result)}]})

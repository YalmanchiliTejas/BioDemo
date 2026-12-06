"""Authenticated diagnostic workspace HTTP routes."""
from typing import Annotated

from fastapi import Depends, Query
from fastapi.responses import Response
from pydantic import Field

from .contracts import ApproveMapping, ApproveOutcome, Hash, OutcomeInput, PacketQuery, ReviewInput, SandboxInput
from .export import render_pdf
from .ingestion import BatchIntake, Contract, Key, MappingDefinition, Scope
from .mcp_server import install_mcp
from .service import DiagnosticService

ROOT = "/v1/diagnostics"


class ScopedRequest(Contract):
    scope: Scope


class DemoRequest(ScopedRequest):
    scenario: Key


class MappingRequest(ScopedRequest):
    definition: MappingDefinition


class LimsRequest(ScopedRequest):
    mapping_version: Key
    columns: Annotated[dict, Field(max_length=6)]
    metadata: Annotated[dict, Field(max_length=15)]


def install_diagnostics(app, platform, ctx_dep, *, development: bool):
    service = DiagnosticService.from_env(platform, development=development)

    def diagnostic_context(ctx=Depends(ctx_dep)):
        service.require_active_demo(ctx.tenant_id)
        return ctx

    def read_scope(tenant_id: Key = Query(), site_id: Key = Query(), product_scope: Key = Query()):
        return Scope(tenant_id=tenant_id, site_id=site_id, product_scope=product_scope)

    @app.get(ROOT + "/scopes")
    def scopes(ctx=Depends(diagnostic_context)):
        return service.list_scopes(ctx)

    @app.get(ROOT + "/packets")
    def packets(scope=Depends(read_scope), ctx=Depends(diagnostic_context)):
        return service.list_packets(ctx, scope)

    @app.get(ROOT + "/packets/{packet_id}")
    def packet(packet_id: Hash, scope=Depends(read_scope), ctx=Depends(diagnostic_context)):
        return service.read(ctx, scope, packet_id)

    @app.get(ROOT + "/packets/{packet_id}/review")
    def reviews(packet_id: Hash, scope=Depends(read_scope), ctx=Depends(diagnostic_context)):
        return service.reviews(ctx, scope, packet_id)

    @app.post(ROOT + "/triage")
    def triage(body: BatchIntake, ctx=Depends(diagnostic_context)):
        return service.run(ctx, body)

    @app.post(ROOT + "/demo")
    def demo(body: DemoRequest, ctx=Depends(diagnostic_context)):
        return service.run_demo(ctx, body.scope, body.scenario)

    @app.get(ROOT + "/mappings")
    def mappings(scope=Depends(read_scope), ctx=Depends(diagnostic_context)):
        return service.list_mappings(ctx, scope)

    @app.post(ROOT + "/mappings")
    def propose_mapping(body: MappingRequest, ctx=Depends(diagnostic_context)):
        return service.propose_mapping(ctx, body.scope, body.definition)

    @app.post(ROOT + "/mappings/approve")
    def approve_mapping(body: ApproveMapping, ctx=Depends(diagnostic_context)):
        return service.approve_mapping(ctx, body.scope, body.mapping_version)

    @app.post(ROOT + "/lims/parse")
    def parse_lims(body: LimsRequest, ctx=Depends(diagnostic_context)):
        return service.parse_lims(ctx, body.scope, body.mapping_version, body.columns, body.metadata)

    @app.post(ROOT + "/outcomes")
    def log_outcome(body: OutcomeInput, ctx=Depends(diagnostic_context)):
        return service.log_outcome(ctx, body)

    @app.post(ROOT + "/outcomes/approve")
    def approve_outcome(body: ApproveOutcome, ctx=Depends(diagnostic_context)):
        return service.approve_outcome(ctx, body)

    @app.post(ROOT + "/review")
    def review(body: ReviewInput, ctx=Depends(diagnostic_context)):
        return service.review(ctx, body)

    @app.get(ROOT + "/audit")
    def audit(scope=Depends(read_scope), packet_id: Hash | None = None, ctx=Depends(diagnostic_context)):
        package = service.audit_export(ctx, scope, packet_id)
        return package

    @app.get(ROOT + "/audit.pdf")
    def pdf(scope=Depends(read_scope), packet_id: Hash | None = None, ctx=Depends(diagnostic_context)):
        content = render_pdf(service.audit_export(ctx, scope, packet_id))
        return Response(content, media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="sievance-diagnostic-audit.pdf"',
                                 "Cache-Control": "private, no-store"})

    @app.post(ROOT + "/narrate")
    def narrate(body: PacketQuery, ctx=Depends(diagnostic_context)):
        return service.narrate(ctx, body.scope, body.packet_id)

    @app.post(ROOT + "/sandbox")
    def sandbox(body: SandboxInput, ctx=Depends(diagnostic_context)):
        return service.sandbox(ctx, body)

    @app.post(ROOT + "/tool-access")
    def tool_access(body: ScopedRequest, ctx=Depends(diagnostic_context)):
        return service.issue_token(ctx, body.scope)

    install_mcp(app, service)

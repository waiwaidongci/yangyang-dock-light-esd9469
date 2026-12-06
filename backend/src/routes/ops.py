from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.cache import client
from src.database import pool
from src.domain import contract, decision
from src.domain.pairing import MAX_LUX_DELTA
from src.enums import Role
from src.models import audit
from src.principal import require


router = APIRouter(tags=["Operations"])


@router.get("/healthz")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@router.get("/api/workflow")
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE,
        "pairing_disassembly": {
            "resource": "/api/lamp-pairings",
            "order_resource": "/api/disassembly-orders",
            "normal_lamp_claim_resource": "/api/normal-lamp-claims",
            "rule": "Approved recheck lamps are paired once with same-batch normal lamps; "
                    f"the reference lux difference must be <= {MAX_LUX_DELTA} lux; maximise the "
                    "pair count first, then minimise the sum of differences; issued orders are "
                    "sequenced by recheck_order (复校顺位) ascending for maintenance.",
            "max_reference_lux_delta": MAX_LUX_DELTA,
            "concurrency": "Warehouse normal-lamp claims and 开拆 are serialized per batch with a "
                            "unique (dataset_id, barcode) claim ledger: whoever commits first owns "
                            "the lamp; the remainder is re-paired to full capacity. Start is "
                            "idempotent: retries reuse the issued 拆检单 and never claim again.",
        },
    }


@router.get("/api/audit")
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)

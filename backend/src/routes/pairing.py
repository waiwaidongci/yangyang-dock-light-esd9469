"""HTTP surface for the paired disassembly (配对拆检) workflow."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.principal import current_user
from src.schemas.pairing import NormalLampClaimInput, PairingCreate
from src.services import pairing as service

router = APIRouter(tags=["Pairing disassembly"])

IdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)
]


@router.post("/api/lamp-pairings/preview")
def preview_pairing(data: PairingCreate, _user=Depends(current_user)):
    """Compute the optimal plan against currently unclaimed normal lamps."""
    return service.preview(data)


@router.post("/api/lamp-pairings", status_code=201)
def create_pairing(
    data: PairingCreate,
    key: IdempotencyKey = None,
    user=Depends(current_user),
):
    return service.create_session(data, user["id"], key)


# Plural resource alias matching the shorter "pairings" naming.
@router.post("/api/pairings/preview", include_in_schema=False)
def preview_pairing_alias(data: PairingCreate, _user=Depends(current_user)):
    return service.preview(data)


@router.post("/api/pairings", status_code=201, include_in_schema=False)
def create_pairing_alias(
    data: PairingCreate,
    key: IdempotencyKey = None,
    user=Depends(current_user),
):
    return service.create_session(data, user["id"], key)


@router.get("/api/lamp-pairings")
def list_pairings(
    run_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_sessions(run_id, limit, offset)


@router.get("/api/pairings", include_in_schema=False)
def list_pairings_alias(
    run_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_sessions(run_id, limit, offset)


@router.get("/api/runs/{run_id}/lamp-pairings")
def list_run_pairings(
    run_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_sessions(run_id, limit, offset)


@router.get("/api/lamp-pairings/{pairing_id}")
def read_pairing(pairing_id: UUID, _user=Depends(current_user)):
    return service.get_session(pairing_id)


@router.get("/api/pairings/{pairing_id}", include_in_schema=False)
def read_pairing_alias(pairing_id: UUID, _user=Depends(current_user)):
    return service.get_session(pairing_id)


@router.post("/api/lamp-pairings/{pairing_id}/start")
def start_pairing(pairing_id: UUID, user=Depends(current_user)):
    """开拆：原子领取正常灯并签发拆检单；重复调用返回同一批单据。"""
    return service.start_session(pairing_id, user["id"])


@router.post("/api/pairings/{pairing_id}/start", include_in_schema=False)
def start_pairing_alias(pairing_id: UUID, user=Depends(current_user)):
    return service.start_session(pairing_id, user["id"])


@router.get("/api/disassembly-orders/{order_id}")
def read_disassembly_order(order_id: UUID, _user=Depends(current_user)):
    """凭拆检单回读两盏条码、复校顺位与照度差。"""
    return service.get_order(order_id)


@router.get("/api/pairing-orders/{order_id}", include_in_schema=False)
def read_disassembly_order_alias(order_id: UUID, _user=Depends(current_user)):
    return service.get_order(order_id)


@router.post("/api/normal-lamp-claims", status_code=201)
def claim_normal_lamp(data: NormalLampClaimInput, user=Depends(current_user)):
    """入库台照常领取同批正常灯；与开拆并发时先领者得。"""
    return service.claim_normal_lamp(data, user["id"])


@router.get("/api/normal-lamp-claims")
def list_normal_lamp_claims(
    dataset_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_claims(dataset_id, limit, offset)

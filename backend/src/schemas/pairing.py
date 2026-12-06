"""Request schemas for the paired disassembly workflow."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.pairing import MAX_LUX_DELTA


class PairingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: UUID
    max_lux_delta: float = Field(default=MAX_LUX_DELTA, gt=0, le=100)


class NormalLampClaimInput(BaseModel):
    """入库台领取一盏同批正常灯（照常领用）。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    barcode: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    run_id: UUID | None = None
    dataset_id: UUID | None = None
    note: str | None = Field(default=None, max_length=200)

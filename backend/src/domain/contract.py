"""Input contract for 码头指示灯巡检异常筛选."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-dock-light-esd'
TITLE = '码头指示灯巡检异常筛选'
METHOD = '广义 ESD 异常检测'
TEAM = '环埠客运码头标识维护组，负责三个泊位的备用灯箱入库台'
WORKFLOW = '维修岗在恒定夹具焊接灯箱后做参考与实测两次照度读数。单点判断使同批多个偏差互相遮蔽，固定照度又混入参考源日内波动，工单缺少统计证据。'
DOWNSTREAM = '向入库台交接基准归一残差、广义 ESD 顺位及需复校的灯箱条码。'
RESOURCE = 'indicator-optical-checks'
SAMPLE_FILE = 'dock-indicator-optical-B3.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'relative_lux_error_pct'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reference_lux: float = Field(ge=20, le=1500)
    measured_lux: float = Field(ge=1, le=3000)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    alpha: float = Field(0.05, ge=0.01, le=0.15)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows

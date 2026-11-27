from pydantic import BaseModel, ConfigDict, Field, constr
from typing import Annotated

from src.domain.blind import DEFAULT_MIN_BATCHES, MAX_LIMIT, MIN_LIMIT


class BlindModelCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: Annotated[str, constr(min_length=2, max_length=140)]
    note: Annotated[str, constr(max_length=500)] = ''


class BlindModelInfo(BaseModel):
    id: int
    name: str
    note: str
    created_at: str


class BlindSeamInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]
    seam_type: Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]
    edge_finish: Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]
    wrinkle_mm: float = Field(ge=0, le=30)


class BlindBatchCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    lot_id: Annotated[str, constr(min_length=1, max_length=64)]
    seams: list[BlindSeamInput] = Field(min_length=1, max_length=500)


class BlindSeamView(BaseModel):
    id: str
    seam_type: str
    edge_finish: str


class BlindBatchInfo(BaseModel):
    id: int
    lot_id: str
    seams: list[BlindSeamView]
    created_at: str
    consumed_by_event: int | None = None
    state: str | None = None


class BlindEventCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: Annotated[str, constr(min_length=2, max_length=140)]
    min_batches: int = Field(default=DEFAULT_MIN_BATCHES, ge=MIN_LIMIT, le=MAX_LIMIT)
    model_ids: list[int] = Field(min_length=1, max_length=20)


class EventBatchAttach(BaseModel):
    model_config = ConfigDict(extra='forbid')
    batch_id: int = Field(gt=0)


class PredictionRow(BaseModel):
    model_config = ConfigDict(extra='forbid')
    batch_id: int
    seam_id: Annotated[str, constr(strip_whitespace=True, min_length=1, max_length=64)]
    pred_mm: float = Field(ge=0, le=30)


class PredictionSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model_id: int = Field(gt=0)
    predictions: list[PredictionRow] = Field(min_length=1, max_length=5000)

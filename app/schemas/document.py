from datetime import datetime

from pydantic import BaseModel, ConfigDict


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    persona_id: str
    filename: str
    ext: str
    size_bytes: int
    status: str
    error: str
    chunk_count: int
    created_at: datetime
    updated_at: datetime

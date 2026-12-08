from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    environment: str
    checks: dict[str, Literal["ok", "error"]]
    features: dict[str, bool]  # switchable features, e.g. {"interview": true}

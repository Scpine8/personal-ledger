from fastapi import APIRouter, Depends

from ledger.config import Settings, get_settings
from ledger.db.engine import _require_postgres
from ledger.schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(settings: Settings = Depends(get_settings)) -> HealthOut:
    _require_postgres(settings.owner_database_url)
    return HealthOut(
        status="ok",
        provider=settings.provider_mode,
        database="postgres",
    )

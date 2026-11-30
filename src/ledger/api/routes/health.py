from fastapi import APIRouter, Depends

from ledger.config import Settings, get_settings
from ledger.schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(settings: Settings = Depends(get_settings)) -> HealthOut:
    url = settings.database_url
    if not url.startswith(("postgres://", "postgresql://", "postgresql+")):
        raise RuntimeError("DATABASE_URL must be a Postgres URL")
    return HealthOut(
        status="ok",
        provider=settings.provider_mode,
        database="postgres",
    )

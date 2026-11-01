from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/api/health")
def health() -> dict:
    """For Railway/Render health checks: confirms the app booted. Deliberately touches nothing else."""
    return {"status": "ok"}

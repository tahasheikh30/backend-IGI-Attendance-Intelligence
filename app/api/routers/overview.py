from fastapi import APIRouter

from app.api.dependencies import Analytics, AnyUser, Directory

router = APIRouter(prefix="/api", tags=["overview"])


@router.get("/overview")
def overview(
    user: AnyUser, analytics: Analytics, days: int = 30, period: str | None = None, company: str | None = None
) -> dict:
    return analytics.overview(user, days, period, company)


@router.get("/companies")
def list_companies(user: AnyUser, directory: Directory) -> list[dict]:
    return directory.companies(user)

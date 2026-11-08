from fastapi import APIRouter

from app.api.dependencies import AnyUser, Uploads

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/data-status")
def data_status(user: AnyUser, uploads: Uploads) -> dict:
    """A token that changes whenever an upload is added or removed, and the last day the data covers. The app polls
    this to tell people that new figures are available; it says nothing about any employee."""
    return uploads.status()

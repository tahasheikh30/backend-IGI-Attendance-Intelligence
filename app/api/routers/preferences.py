from fastapi import APIRouter

from app.api.dependencies import AnyUser, Preferences
from app.domain.preferences import Preferences as PreferencesBody

router = APIRouter(prefix="/api/me", tags=["preferences"])


@router.get("/preferences")
def get_preferences(user: AnyUser, preferences: Preferences) -> dict:
    """The signed in person's own settings (the defaults until they save some)."""
    return {"preferences": preferences.get(user)}


@router.put("/preferences")
def save_preferences(body: PreferencesBody, user: AnyUser, preferences: Preferences) -> dict:
    """Replace the signed in person's settings. The whole document is sent every time; unknown fields are refused."""
    return {"preferences": preferences.save(user, body)}

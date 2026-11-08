"""
A person's own settings: what the app announces to them and how it opens.

These are cosmetic and informational. They never widen or narrow what an account may see (that is
``app.domain.access``), so the server only needs to make sure the document has the right shape and that every
value is one the app knows how to honour. Unknown fields are refused on the way in so the document cannot grow
into a place to park arbitrary data.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

# The periods the navbar offers; the dashboard endpoints accept these windows.
ALLOWED_DAYS = (30, 90, 180, 365)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotificationCategories(_Strict):
    """Which kinds of message a person wants to hear about. ``uploads`` and ``users`` only ever fire for admins."""

    data: bool = True  # new attendance data has been uploaded
    access: bool = True  # your own role or department access changed
    uploads: bool = True  # an upload you made finished, failed or was removed
    users: bool = True  # account changes you made (created, promoted, deactivated ...)


class NotificationPreferences(_Strict):
    enabled: bool = True  # off: nothing is announced and the list stays empty (errors are still shown)
    popups: bool = True  # off: messages go to the notifications list without a pop-up
    categories: NotificationCategories = NotificationCategories()


class DisplayPreferences(_Strict):
    default_view: Literal["overview", "analytics"] = "overview"  # where a new session opens
    default_days: Literal[30, 90, 180, 365] = 30  # the period a new session starts on
    theme: Literal["light", "dark"] = "light"  # the colour scheme the app is drawn in


class Preferences(_Strict):
    notifications: NotificationPreferences = NotificationPreferences()
    display: DisplayPreferences = DisplayPreferences()

    @classmethod
    def from_stored(cls, raw: object) -> "Preferences":
        """What was saved, or the defaults when nothing was or it no longer fits (an old shape must not lock anyone out)."""
        if not isinstance(raw, dict):
            return cls()
        display = raw.get("display")
        if isinstance(display, dict) and "density" in display:
            # an earlier version stored a "density" choice; it no longer exists, so drop it rather than lose the rest
            raw = {**raw, "display": {k: v for k, v in display.items() if k != "density"}}
        try:
            return cls.model_validate(raw)
        except ValidationError:
            return cls()

"""Each person's own settings (see ``app.domain.preferences``). Any signed in account may read and change its own."""

from app.core.clock import Clock
from app.domain.access import CurrentUser
from app.domain.preferences import Preferences
from app.repositories.unit_of_work import UnitOfWorkFactory


class PreferenceService:
    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    def get(self, user: CurrentUser) -> dict:
        with self._uow_factory() as uow:
            stored = uow.preferences.get(user.id)
        return Preferences.from_stored(stored).model_dump()

    def save(self, user: CurrentUser, prefs: Preferences) -> dict:
        document = prefs.model_dump()
        with self._uow_factory() as uow:
            uow.preferences.save(user.id, document, self._clock.now().isoformat(timespec="seconds"))
        return document

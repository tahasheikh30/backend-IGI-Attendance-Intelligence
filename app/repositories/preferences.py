import json

from app.core.database import Connection


class PreferenceRepository:
    """One settings document per account."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def get(self, user_id: int) -> dict | None:
        row = self._conn.query_one("SELECT prefs FROM user_preferences WHERE user_id = %s", (user_id,))
        return row["prefs"] if row else None

    def save(self, user_id: int, prefs: dict, updated_at: str) -> None:
        self._conn.run(
            "INSERT INTO user_preferences (user_id, prefs, updated_at) VALUES (%s, %s::jsonb, %s) "
            "ON CONFLICT (user_id) DO UPDATE SET prefs = EXCLUDED.prefs, updated_at = EXCLUDED.updated_at",
            (user_id, json.dumps(prefs), updated_at),
        )

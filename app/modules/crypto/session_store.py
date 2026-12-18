from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock


@dataclass
class EncryptionSession:
    """
    Stores encryption information for one frontend session.
    """

    aes_key: bytes
    created_at: datetime
    expires_at: datetime


class EncryptionSessionStore:

    def __init__(self):
        self._sessions: dict[str, EncryptionSession] = {}
        self._lock = Lock()

    def create(
        self,
        session_id: str,
        aes_key: bytes,
        ttl_minutes: int = 30,
    ) -> None:

        now = datetime.now(timezone.utc)

        session = EncryptionSession(
            aes_key=aes_key,
            created_at=now,
            expires_at=now + timedelta(minutes=ttl_minutes),
        )

        with self._lock:
            self._sessions[session_id] = session

    def get(
        self,
        session_id: str,
    ) -> EncryptionSession | None:

        with self._lock:
            session = self._sessions.get(session_id)

            if not session:
                return None

            now = datetime.now(timezone.utc)

            if now >= session.expires_at:
                del self._sessions[session_id]
                return None

            return session

    def delete(
        self,
        session_id: str,
    ) -> None:

        with self._lock:
            self._sessions.pop(session_id, None)


encryption_session_store = EncryptionSessionStore()
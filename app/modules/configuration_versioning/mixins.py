from sqlalchemy import Integer, text
from sqlalchemy.orm import Mapped, mapped_column

class ConfigVersionMixin:
    """
    Reusable current-version field for versioned configuration entities.

    Every new configuration starts at version 1.
    The version is incremented by the configuration versioning service
    whenever a meaningful configuration change is recorded.
    """
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
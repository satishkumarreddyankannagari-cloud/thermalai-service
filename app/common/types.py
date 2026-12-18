from uuid import UUID

from sqlalchemy import BINARY
from sqlalchemy.types import TypeDecorator


class UUIDBinary(TypeDecorator):
    """
    Store UUID values as BINARY(16) in MySQL
    while keeping UUID objects in Python.
    """

    impl = BINARY(16)
    cache_ok = True

    def process_bind_param(
        self,
        value: UUID | str | None,
        dialect,
    ) -> bytes | None:
        if value is None:
            return None

        if isinstance(value, UUID):
            return value.bytes

        if isinstance(value, str):
            return UUID(value).bytes

        if isinstance(value, (bytes, bytearray)):
            if len(value) == 16:
                return bytes(value)
            raise ValueError(
                f"Invalid UUID bytes length {len(value)}: {value!r}"
            )

        raise ValueError(
            f"Invalid UUID value: {value!r}"
        )

    def process_result_value(
        self,
        value: bytes | None,
        dialect,
    ) -> UUID | None:
        if value is None:
            return None

        return UUID(bytes=value)
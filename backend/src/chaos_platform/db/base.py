"""Declarative base, naming conventions and the column helpers models share.

Every table in the platform carries a UUID primary key and a timezone-aware
``created_at``. Keeping those, the constraint naming convention and the enum
helper in one place is what lets Alembic autogenerate stable, reversible
migrations: unnamed constraints get server-assigned names that a downgrade
cannot refer to.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from sqlalchemy import DateTime, Enum as SaEnum, MetaData, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# ``none_as_null`` matters more than it looks: by default SQLAlchemy stores a
# Python ``None`` as the JSON value ``null``, which satisfies a NOT NULL
# column. A ledger row whose inverse operation is JSON ``null`` is exactly
# the unusable row the NOT NULL was added to prevent.
JSON_DOCUMENT = JSONB(none_as_null=True)

# Alembic renders constraint names from this convention, so a downgrade can
# always name what the matching upgrade created.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for every platform model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UuidPrimaryKeyMixin:
    """A client-generated UUID primary key.

    Generating the id in Python rather than in the database lets a caller
    build a whole object graph before it flushes anything.
    """

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4
    )


class CreatedAtMixin:
    """A server-stamped creation timestamp."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TimestampMixin(CreatedAtMixin):
    """Creation and last-modification timestamps for mutable rows."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


def enum_column(python_enum: type[Enum], *, name: str, **kwargs: Any) -> Any:
    """Declare a column holding one member of ``python_enum``.

    Stored as a length-checked ``VARCHAR`` with a ``CHECK`` constraint rather
    than a native Postgres ``ENUM``. A native type survives ``DROP TABLE``, so
    a downgrade would leave the type behind and the next upgrade would fail on
    "type already exists"; a check constraint goes away with its table.
    """
    values = [str(member.value) for member in python_enum]
    column_type = SaEnum(
        python_enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=max(len(value) for value in values),
        # Store the member's value, so a row stays readable in psql.
        values_callable=lambda enum_cls: [str(m.value) for m in enum_cls],
    )
    return mapped_column(column_type, **kwargs)

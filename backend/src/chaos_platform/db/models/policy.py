"""The policy snapshot a run is pinned to.

Design section 10 requires a run to record the safety policy that was in
force, so a later policy change cannot silently rewrite the conditions a
stored result was produced under.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..base import JSON_DOCUMENT, Base, CreatedAtMixin, UuidPrimaryKeyMixin

CHECKSUM_LENGTH = 64


def policy_checksum(document: Mapping[str, Any]) -> str:
    """Return the SHA-256 of a policy document in canonical JSON form.

    Sorting keys and fixing the separators makes the digest depend on the
    policy's content alone, so two runs can be compared without diffing the
    whole document.
    """
    canonical = json.dumps(dict(document), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PolicySnapshot(UuidPrimaryKeyMixin, CreatedAtMixin, Base):
    """An immutable copy of the safety policy as it stood at one moment."""

    __tablename__ = "policy_snapshot"
    __table_args__ = (
        UniqueConstraint("name", "checksum", name="uq_policy_snapshot_name_checksum"),
    )

    name: Mapped[str] = mapped_column(String(128))
    checksum: Mapped[str] = mapped_column(String(CHECKSUM_LENGTH), index=True)
    document: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT)

    @classmethod
    def of(cls, *, name: str, document: Mapping[str, Any]) -> "PolicySnapshot":
        """Build a snapshot of ``document`` with its checksum already computed.

        The document is copied, so a later edit of the caller's mapping cannot
        reach the stored snapshot.
        """
        copied = dict(document)
        return cls(name=name, checksum=policy_checksum(copied), document=copied)

"""The policy snapshot's checksum and its copy-on-construction behaviour."""

from __future__ import annotations

from chaos_platform.db.models import PolicySnapshot, policy_checksum

DOCUMENT = {"max_severity": 3, "allowed_targets": ["demo-orders", "demo-gateway"]}
CHECKSUM_LENGTH = 64


def test_the_checksum_ignores_key_order() -> None:
    # Arrange
    reordered = {"allowed_targets": DOCUMENT["allowed_targets"],
                 "max_severity": DOCUMENT["max_severity"]}

    # Act / Assert
    assert policy_checksum(DOCUMENT) == policy_checksum(reordered)


def test_the_checksum_changes_with_the_content() -> None:
    assert policy_checksum(DOCUMENT) != policy_checksum({**DOCUMENT, "max_severity": 4})


def test_the_checksum_is_a_full_sha256_digest() -> None:
    assert len(policy_checksum(DOCUMENT)) == CHECKSUM_LENGTH


def test_of_computes_the_checksum_for_the_document() -> None:
    # Act
    snapshot = PolicySnapshot.of(name="default", document=DOCUMENT)

    # Assert
    assert snapshot.checksum == policy_checksum(DOCUMENT)
    assert snapshot.name == "default"


def test_of_copies_the_document_it_was_given() -> None:
    # A later edit of the caller's mapping must not reach a stored snapshot.
    # Arrange
    mutable = dict(DOCUMENT)

    # Act
    snapshot = PolicySnapshot.of(name="default", document=mutable)
    mutable["max_severity"] = 5

    # Assert
    assert snapshot.document["max_severity"] == 3

"""The validator checks structure, so the tests feed it broken structure.

Each case is a bundle that is wrong in exactly one way, because a validator
that reports "something is wrong" for everything is no more useful than no
validator. The exit codes matter too: the export workflow runs it with
--strict and stops on a non-zero, so a validator that exits 0 on a broken
bundle would let the mirror rot silently.
"""

from __future__ import annotations

from pathlib import Path

import okf_validate


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def levels(findings: list[okf_validate.Finding]) -> list[str]:
    return [f.level for f in findings]


def test_a_generated_bundle_passes_strict(bundle: Path) -> None:
    assert okf_validate.validate(bundle) == []
    assert okf_validate.main([str(bundle), "--strict"]) == okf_validate.EXIT_OK


def test_a_missing_index_is_an_error(tmp_path: Path) -> None:
    # Arrange
    write(tmp_path / "tasks/1.md", "---\ntype: Task\ntitle: t\ndescription: d\n---\n")

    # Act
    findings = okf_validate.validate(tmp_path)

    # Assert
    assert any("no index.md" in f.message for f in findings)


def test_the_wrong_okf_version_is_an_error(bundle: Path) -> None:
    # Arrange
    index = bundle / "index.md"
    index.write_text(
        index.read_text(encoding="utf-8").replace("okf_version: 0.3", "okf_version: 0.2"),
        encoding="utf-8",
    )

    # Act
    findings = okf_validate.validate(bundle)

    # Assert
    assert any("okf_version" in f.message for f in findings)
    assert "error" in levels(findings)


def test_a_concept_without_a_type_is_an_error(bundle: Path) -> None:
    # Arrange
    write(bundle / "tasks/999.md", "---\ntitle: No type\ndescription: d\n---\n")

    # Act / Assert
    assert any(f.message == "no type" for f in okf_validate.validate(bundle))


def test_unparseable_frontmatter_is_an_error(bundle: Path) -> None:
    write(bundle / "tasks/998.md", "---\ntype: [unclosed\n---\n")

    assert any("unparseable" in f.message for f in okf_validate.validate(bundle))


def test_a_file_with_no_frontmatter_is_an_error(bundle: Path) -> None:
    write(bundle / "tasks/997.md", "# Just a heading\n")

    assert any("no YAML frontmatter" in f.message for f in okf_validate.validate(bundle))


def test_a_bad_lifecycle_value_is_an_error(bundle: Path) -> None:
    write(
        bundle / "tasks/996.md",
        "---\ntype: Task\ntitle: t\ndescription: d\nstatus: in-review\n---\n",
    )

    findings = okf_validate.validate(bundle)
    assert any("not an OKF lifecycle" in f.message for f in findings)


def test_a_bad_generated_timestamp_is_an_error(bundle: Path) -> None:
    write(
        bundle / "tasks/995.md",
        "---\ntype: Task\ntitle: t\ndescription: d\n"
        "generated:\n  by: process:x\n  at: yesterday\n---\n",
    )

    assert any("not a timestamp" in f.message for f in okf_validate.validate(bundle))


def test_a_missing_title_or_description_is_only_a_warning(bundle: Path) -> None:
    """Structure, not truth: a thin concept is worth saying, not worth failing."""
    # Arrange
    write(bundle / "tasks/994.md", "---\ntype: Task\n---\n")

    # Act
    findings = [f for f in okf_validate.validate(bundle) if f.path == "tasks/994.md"]

    # Assert
    assert levels(findings) and set(levels(findings)) == {"warning"}


def test_a_link_to_nothing_is_a_warning_that_strict_fails_on(bundle: Path) -> None:
    # Arrange
    write(
        bundle / "tasks/993.md",
        "---\ntype: Task\ntitle: t\ndescription: d\n---\n\n"
        "## Depends on\n\n- [gone](/tasks/4242.md)\n",
    )

    # Act / Assert
    assert any("points at nothing" in f.message for f in okf_validate.validate(bundle))
    assert okf_validate.main([str(bundle)]) == okf_validate.EXIT_OK
    assert okf_validate.main([str(bundle), "--strict"]) == okf_validate.EXIT_ERRORS


def test_a_misordered_log_is_an_error(bundle: Path) -> None:
    write(
        bundle / "log.md",
        "---\ntype: Log\ntitle: log\n---\n\n"
        "- 2027-01-02T00:00:00Z later\n- 2027-01-01T00:00:00Z earlier\n",
    )

    assert any("out of order" in f.message for f in okf_validate.validate(bundle))


def test_an_ordered_log_passes(bundle: Path) -> None:
    write(
        bundle / "log.md",
        "---\ntype: Log\ntitle: log\n---\n\n"
        "- 2027-01-01T00:00:00Z earlier\n- 2027-01-02T00:00:00Z later\n",
    )

    assert not [f for f in okf_validate.validate(bundle) if "out of order" in f.message]


def test_a_bundle_that_is_not_a_directory_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "file.md"
    path.write_text("", encoding="utf-8")

    assert okf_validate.validate(path)[0].level == "error"


def test_json_output_lists_the_findings(bundle: Path, capsys) -> None:
    # Arrange
    write(bundle / "tasks/992.md", "---\ntitle: No type\ndescription: d\n---\n")

    # Act
    code = okf_validate.main([str(bundle), "--json"])
    printed = capsys.readouterr().out

    # Assert
    assert code == okf_validate.EXIT_ERRORS
    assert '"errors"' in printed
    assert "no type" in printed


def test_a_finding_reads_as_one_line() -> None:
    finding = okf_validate.Finding("error", "tasks/1.md", "no type")

    assert str(finding) == "ERROR   tasks/1.md: no type"

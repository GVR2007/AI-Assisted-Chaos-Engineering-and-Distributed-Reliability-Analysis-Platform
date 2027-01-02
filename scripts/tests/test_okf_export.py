"""The exporter's three load-bearing behaviours, and the shapes around them.

The bundle is a mirror nobody reads back, which means a bug here is quiet:
the graph stays correct and only the thing people look at is wrong. So the
tests aim at the ways it could be quietly wrong -- exporting an issue that
is not a task, rewriting files that did not change, deleting a directory it
was pointed at by mistake -- rather than at the happy path alone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import okf_export
from conftest import FIXED_TIME, issue


def read(bundle: Path, relative: str) -> str:
    return (bundle / relative).read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Only tasks and features become concepts
# --------------------------------------------------------------------------


def test_an_unlabelled_issue_never_becomes_a_task(graph, pr_files) -> None:
    """Bug reports share the issue numbering with tasks.

    Exporting one would add a task concept with no description and no
    acceptance behind it, which reads exactly like a real task nobody has
    filled in yet.
    """
    # Act
    concepts = okf_export.build(graph, pr_files)

    # Assert
    assert not [c for c in concepts if c.path == "tasks/103"]
    assert {c.path for c in concepts if c.type == "Task"} == {"tasks/101", "tasks/102"}


def test_a_feature_collects_its_sub_tasks(graph, pr_files) -> None:
    # Act
    concepts = {c.path: c for c in okf_export.build(graph, pr_files)}

    # Assert
    feature = concepts["features/100-foundation"]
    headings = dict(feature.sections)
    assert len(headings["Sub-tasks"]) == 2


def test_a_task_carries_its_status_and_note(graph, pr_files) -> None:
    """The newest note: comment wins; ordinary chatter is not a note."""
    # Act
    concepts = {c.path: c for c in okf_export.build(graph, pr_files)}

    # Assert
    task = concepts["tasks/102"]
    assert task.extensions["x-gtp-status"] == "blocked"
    assert task.extensions["x-gtp-note"] == "waiting on the skeleton"


def test_a_task_closed_as_not_planned_is_deprecated(pr_files) -> None:
    """OKF's lifecycle, which is not the task's status.

    A task closed as completed is finished work and stays active; one closed
    as not planned is knowledge that was withdrawn.
    """
    # Arrange
    withdrawn = issue(
        1, "Abandoned", ["task", "status:none"], state="CLOSED", stateReason="NOT_PLANNED"
    )
    finished = issue(
        2, "Finished", ["task", "status:done"], state="CLOSED", stateReason="COMPLETED"
    )

    # Act
    concepts = {c.path: c for c in okf_export.build([withdrawn, finished], pr_files)}

    # Assert
    assert concepts["tasks/1"].lifecycle == "deprecated"
    assert concepts["tasks/2"].lifecycle == "active"


# --------------------------------------------------------------------------
# Names that cannot collide
# --------------------------------------------------------------------------


def test_two_paths_that_slug_alike_get_different_concepts() -> None:
    """Without the digest the bundle would report one file where two changed."""
    assert okf_export.file_concept_name("src/__init__.py") != okf_export.file_concept_name(
        "src/init.py"
    )


def test_a_long_title_cannot_exceed_the_filename_limit() -> None:
    assert len(okf_export.slugify("x " * 200)) <= okf_export.SLUG_LIMIT


def test_a_concept_may_not_take_a_reserved_name(tmp_path: Path) -> None:
    # Arrange: index.md and log.md mean something to OKF.
    concept = okf_export.Concept(path="tasks/index", type="Task", title="Sneaky")

    # Act / Assert
    with pytest.raises(okf_export.ExportError, match="reserved name"):
        okf_export.write_bundle(tmp_path / "knowledge", [concept], FIXED_TIME)


# --------------------------------------------------------------------------
# Writing only what changed
# --------------------------------------------------------------------------


def test_an_export_that_changes_nothing_writes_nothing(
    bundle: Path, graph, pr_files
) -> None:
    """Otherwise the export workflow commits noise on a schedule."""
    # Act: the same input again.
    changed = okf_export.write_bundle(
        bundle, okf_export.build(graph, pr_files), FIXED_TIME
    )

    # Assert
    assert changed == 0


def test_generated_at_comes_from_the_issue_not_the_clock(graph, pr_files) -> None:
    """Taking the clock would rewrite every file on every run."""
    # Act: no --generated-at, so each concept falls back to its own updatedAt.
    concepts = {c.path: c for c in okf_export.build(graph, pr_files)}
    rendered = concepts["tasks/102"].render("")

    # Assert
    assert "2027-01-01T10:00:00Z" in rendered


def test_a_concept_that_disappears_is_removed(bundle: Path, pr_files) -> None:
    # Arrange
    assert (bundle / "tasks/102.md").exists()

    # Act: re-export with that task gone.
    okf_export.write_bundle(
        bundle,
        okf_export.build([issue(101, "Project skeleton", ["task"])], pr_files),
        FIXED_TIME,
    )

    # Assert
    assert not (bundle / "tasks/102.md").exists()


# --------------------------------------------------------------------------
# The guard on --out
# --------------------------------------------------------------------------


def test_a_directory_of_unrelated_markdown_is_refused(tmp_path: Path) -> None:
    """The writer deletes Markdown it did not generate.

    Pointed at a documentation directory by mistake, it would empty it, and
    the mistake is an easy one: `--out docs` is a plausible typo for
    `--out knowledge`.
    """
    # Arrange
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "design.md").write_text("# Design", encoding="utf-8")

    # Act / Assert
    with pytest.raises(okf_export.ExportError, match="refusing"):
        okf_export.check_out_directory(docs)


def test_an_existing_bundle_is_accepted(bundle: Path) -> None:
    okf_export.check_out_directory(bundle)


def test_an_absent_or_empty_directory_is_accepted(tmp_path: Path) -> None:
    okf_export.check_out_directory(tmp_path / "missing")
    okf_export.check_out_directory(tmp_path)


def test_a_file_where_a_directory_belongs_is_refused(tmp_path: Path) -> None:
    # Arrange
    not_a_directory = tmp_path / "knowledge"
    not_a_directory.write_text("", encoding="utf-8")

    # Act / Assert
    with pytest.raises(okf_export.ExportError, match="not a directory"):
        okf_export.check_out_directory(not_a_directory)


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------


def test_the_offline_run_produces_a_bundle(
    tmp_path: Path, issues_file: Path, pr_files
) -> None:
    # Arrange
    pr_path = tmp_path / "prs.json"
    pr_path.write_text(json.dumps({str(k): v for k, v in pr_files.items()}), encoding="utf-8")
    out = tmp_path / "knowledge"

    # Act
    code = okf_export.main(
        [
            "--issues", str(issues_file),
            "--pr-files", str(pr_path),
            "--out", str(out),
            "--generated-at", FIXED_TIME,
        ]
    )

    # Assert
    assert code == 0
    assert "okf_version: 0.3" in read(out, "index.md")
    assert (out / "tasks/101.md").exists()


def test_repo_and_issues_are_mutually_exclusive(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        okf_export.main(["--repo", "a/b", "--issues", "x.json", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        okf_export.main(["--out", str(tmp_path)])


def test_a_refused_output_directory_exits_one(tmp_path: Path, issues_file: Path) -> None:
    # Arrange
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "design.md").write_text("# Design", encoding="utf-8")

    # Act
    code = okf_export.main(["--issues", str(issues_file), "--out", str(docs)])

    # Assert
    assert code == 1


# --------------------------------------------------------------------------
# Rendering details
# --------------------------------------------------------------------------


def test_the_index_groups_tasks_by_status(bundle: Path) -> None:
    index = read(bundle, "index.md")

    assert "### done (1)" in index
    assert "### blocked (1)" in index


def test_edges_are_links_under_their_heading(bundle: Path) -> None:
    """OKF links are untyped, so the heading is what carries the relationship."""
    task = read(bundle, "tasks/102.md")

    assert "## Depends on" in task
    assert "[Task 101 — Project skeleton](/tasks/101.md)" in task


def test_a_value_that_would_break_yaml_is_quoted() -> None:
    assert okf_export._scalar("status:done") == '"status:done"'
    assert okf_export._scalar("true") == '"true"'
    assert okf_export._scalar("plain") == "plain"
    assert okf_export._scalar("") == '""'


def test_a_body_without_a_description_heading_still_yields_one() -> None:
    assert okf_export.first_paragraph("Just prose, no headings.") == "Just prose, no headings."
    assert okf_export.first_paragraph(None) == ""


def test_a_task_with_no_status_label_reads_as_none() -> None:
    assert okf_export.status_of(issue(1, "x", ["task"])) == "none"


def test_a_title_prefix_is_not_doubled() -> None:
    """The issue forms prefix titles, and a concept prefixes them again.

    Without this the bundle reads "Task 47 — Task 6: Toxiproxy data path",
    which is how it first came out.
    """
    assert okf_export.clean_title("Task 6: Toxiproxy data path") == "Toxiproxy data path"
    assert okf_export.clean_title("Feature: Foundation") == "Foundation"
    assert okf_export.clean_title("Task: Something") == "Something"


def test_a_title_that_is_only_a_prefix_survives() -> None:
    """A task genuinely called "Feature" keeps its name rather than losing it."""
    assert okf_export.clean_title("Feature") == "Feature"
    assert okf_export.clean_title("") == ""

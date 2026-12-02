"""Verify comment implementer dispatch and resume use the shared role record."""

from _fence_harness import RESOLVE_MODES


def test_comment_implementer_records_spawn_and_matching_return() -> None:
    """The dispatch brackets the fallback Agent call with the matching attempt's recorders."""
    source = (RESOLVE_MODES / "comment-dispatch.md").read_text(encoding="utf-8").splitlines()
    start = source.index("### 12a: Dispatch")
    end = next(index for index, line in enumerate(source) if line.startswith("### 12b:"))
    dispatch = source[start:end]
    spawn = next(index for index, line in enumerate(dispatch) if 'name="comment-impl"' in line)
    before = [line for line in dispatch[:spawn] if "**Roles spawned**" in line]
    after = [line for line in dispatch[spawn + 1 :] if "**Roles returned**" in line]

    assert len(before) == len(after) == 1
    assert all(
        "`run-coordination.md`" in line and "WATCH_BATCH" in line and "WATCH_ATTEMPT" in line for line in before + after
    )
    assert "`comment`" in before[0]
    assert "`comment.attempt-2`" in before[0]
    assert "matching" in after[0]
    assert "before" in after[0]
    assert "`WATCH_ROLE=comment-impl`" in after[0]
    assert "recorded `returned`" in after[0]

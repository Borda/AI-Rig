"""Exercise setup commands against disposable homes and preserve user-owned content on failure."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import build_blueprint_manifest as bbm
import pytest
from _hook_env import _bash_runs_posix_script, _symlinks_supported
from _limits import HANG_LIMIT
from _planted_links import LinkPlanter, each_link_kind

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/setup/SKILL.md"
_SHELL = pytest.mark.skipif(not _bash_runs_posix_script(), reason="requires a working Bash")
_LINK = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
_SHELLS = [shell for shell in ("bash", "zsh") if shutil.which(shell)]


def _blocks(heading: str) -> list[str]:
    """Read Bash fences from one setup section without depending on prose wrapping."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    blocks: list[list[str]] = []
    inside = False
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        if line == "```bash" and not inside:
            blocks.append([])
            inside = True
        elif line == "```" and inside:
            inside = False
        elif inside:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


@pytest.fixture(params=_SHELLS)
def setup_home(tmp_path: Path, request: pytest.FixtureRequest) -> dict[str, str]:
    """Prepare settings, plugin sources and session files isolated from the real home."""
    (tmp_path / ".claude/rules").mkdir(parents=True)
    (tmp_path / ".claude/settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
    installed = tmp_path / ".claude/plugins/cache/borda-ai-rig/foundry/1.0.0"
    (installed / ".claude-plugin").mkdir(parents=True)
    (installed / ".claude-plugin/plugin.json").write_text('{"name":"foundry"}', encoding="utf-8")
    (installed / "hooks").mkdir()
    (installed / "hooks/statusline.js").write_text("", encoding="utf-8")
    (installed / "bin").mkdir()
    canonical = _PLUGIN.parent / "cc_oss/bin/parse-skill-flags.py"
    parser = canonical if canonical.is_file() else _PLUGIN / "bin/parse-skill-flags.py"
    shutil.copyfile(parser, installed / "bin/parse-skill-flags.py")
    shutil.copyfile(_PLUGIN / "CLAUDE.src.md", installed / "CLAUDE.src.md")
    for writer in ("write_sentinel.py", "_sentinel_io.py", "setup_policy.py"):
        shutil.copyfile(_PLUGIN / "bin" / writer, installed / "bin" / writer)
    (tmp_path / ".claude/plugins/installed_plugins.json").write_text(
        json.dumps({"plugins": {"foundry@borda-ai-rig": [{"installPath": installed.as_posix()}]}}), encoding="utf-8"
    )
    (tmp_path / "project").mkdir()
    (tmp_path / "setup-plugin-root-preserve").write_text(_PLUGIN.as_posix() + "\n", encoding="utf-8")
    (tmp_path / "foundry-setup-approve-preserve").write_text("true\n", encoding="utf-8")
    return {
        **os.environ,
        "HOME": tmp_path.as_posix(),
        "USERPROFILE": str(tmp_path),
        "TMPDIR": tmp_path.as_posix(),
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "TEST_INSTALL": installed.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "preserve",
        "CSID": "preserve",
        "ARGUMENTS": "--approve",
        "SETUP_TEST_SHELL": request.param,
    }


def _run(env: dict[str, str], block: str, prefix: str = "") -> subprocess.CompletedProcess[str]:
    """Run the actual skill command with the project's Python in a fresh shell."""
    python = f'python() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n'
    return subprocess.run(
        [env["SETUP_TEST_SHELL"], "-c", python + prefix + block],
        env=env,
        cwd=Path(env["HOME"]) / "project",
        encoding="utf-8",
        capture_output=True,
        timeout=HANG_LIMIT,
        check=False,
    )


def _apply_hook_filter(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the shipped apply classifier, a fixed block with the literal ``--apply``."""
    return _run(env, _blocks("## Step 3:")[2])


@pytest.mark.parametrize("index", [0, 1, 2])
def test_policy_branch_admitted_by_blueprint(index: int) -> None:
    """Setup can run each policy operation under its installed plugin's complete-block permission."""
    command = bbm.normalize(_blocks("## Step 12:")[index])
    entries, _ = bbm.block_entries(command, _SKILL.name, plugin_name="foundry")
    assert entries.get(bbm.sha256_text(command), {}).get("kind") == "block", bbm.unlisted_command(command)


def test_hook_cleanup_uses_the_scoped_settings_helper() -> None:
    """Setup delegates hook classification to its guarded helper instead of importing private writers."""
    lines = _blocks("## Step 3:")[1].splitlines()
    command = next(line for line in lines if "filter-foundry-hooks" in line)
    assert 'settings_json.py" filter-foundry-hooks ~/.claude/settings.json' in command
    assert '--root "$PLUGIN_ROOT" --dry-run' in command
    assert not any("from settings_json import" in line for line in lines)
    apply = next(line for line in _blocks("## Step 3:")[2].splitlines() if "filter-foundry-hooks" in line)
    assert '--root "$PLUGIN_ROOT" --apply' in apply
    assert "hooks-mode" not in _SKILL.read_text(encoding="utf-8")


def test_statusline_reads_bracket_ownership_probe_before_write() -> None:
    """Setup checks executed hook ownership before choosing whether a stale status line can be replaced."""
    blocks = _blocks("## Step 4:")
    command = next(line for block in blocks for line in block.splitlines() if "statusline-owned" in line)
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    read = next(i for i, line in enumerate(lines) if "Read the existing `statusLine`" in line)
    assert read < lines.index(command)
    recheck = next(i for i, line in enumerate(lines) if "Read `statusLine` again" in line)
    write = next(i for i, line in enumerate(lines) if "set-statusline" in line)
    assert lines.index(command) < recheck < write
    assert "including absence" in lines[recheck]
    assert "restart Step 4" in lines[recheck]
    assert 'settings_json.py" statusline-owned ~/.claude/settings.json --root "$PLUGIN_ROOT"' in command


@pytest.mark.integration
@_SHELL
def test_permissions_guide_creates_project_directory(setup_home: dict[str, str]) -> None:
    """A fresh repository gets the guide even before its .claude directory exists."""
    project = Path(setup_home["HOME"]) / "project"
    (project / ".git").mkdir()
    result = _run(setup_home, _blocks("## Step 6:")[-1])
    assert result.returncode == 0, result.stderr
    assert (project / ".claude/permissions-guide.md").read_bytes() == (_PLUGIN / "permissions-guide.md").read_bytes()
    assert "copied:" in result.stdout


@pytest.mark.integration
@_SHELL
def test_permissions_guide_failure_never_reports_copied(setup_home: dict[str, str]) -> None:
    """A destination blocked by a regular file stops setup without a success line."""
    project = Path(setup_home["HOME"]) / "project"
    (project / ".git").mkdir()
    (project / ".claude").write_text("keep", encoding="utf-8")
    result = _run(setup_home, _blocks("## Step 6:")[-1])
    assert result.returncode != 0
    assert "copied:" not in result.stdout
    assert (project / ".claude").read_text(encoding="utf-8") == "keep"


@pytest.mark.integration
@_SHELL
def test_permissions_guide_outside_repository_is_skipped(setup_home: dict[str, str]) -> None:
    """Global setup skips its project-only guide when invoked outside a repository."""
    result = _run(setup_home, "\n".join(_blocks("## Step 6:")))
    assert result.returncode == 0, result.stderr
    assert "skip" in result.stdout.lower()
    assert not (Path(setup_home["HOME"]) / "project/.claude").exists()


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    ("heading", "index"),
    [
        pytest.param("## Step 11:", 0, id="state-check"),
        pytest.param("## Step 12:", 0, id="write-absent"),
        pytest.param("## Step 12:", 1, id="replace"),
        pytest.param("## Step 12:", 2, id="side-by-side"),
    ],
)
def test_claude_blocks_require_resolved_root(setup_home: dict[str, str], heading: str, index: int) -> None:
    """Missing root state stops each CLAUDE.md path before it offers or performs a write."""
    home = Path(setup_home["HOME"])
    (home / "setup-plugin-root-preserve").unlink()
    (Path(setup_home["TEST_INSTALL"]) / ".orphaned_at").touch()
    live = home / ".claude/CLAUDE.md"
    live.write_text("my policy", encoding="utf-8")
    result = _run(setup_home, _blocks(heading)[index])
    assert result.returncode != 0
    assert "PLUGIN_ROOT" in result.stdout + result.stderr or "foundry" in result.stderr
    assert live.read_text(encoding="utf-8") == "my policy"
    assert not list(live.parent.glob("CLAUDE.md.bak-*"))


@pytest.mark.integration
@_SHELL
def test_claude_replacement_stops_when_backup_fails(setup_home: dict[str, str]) -> None:
    """An unavailable backup leaves the live policy unchanged and never prints wrote."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_text("my policy", encoding="utf-8")
    prefix = 'cp() { case "$2" in *.bak-*) return 1 ;; *) command cp "$@" ;; esac; }\n'
    result = _run(setup_home, _blocks("## Step 12:")[1], prefix)
    assert result.returncode != 0
    assert live.read_text(encoding="utf-8") == "my policy"
    assert "wrote:" not in result.stdout


@pytest.mark.integration
@_SHELL
def test_claude_write_failure_is_reported(setup_home: dict[str, str]) -> None:
    """A failed CLAUDE.md backup copy stops replacement without a success message."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_text("my policy", encoding="utf-8")
    result = _run(setup_home, _blocks("## Step 12:")[1], "cp() { echo 'copy failed' >&2; return 1; }\n")
    assert result.returncode != 0
    assert "copy failed" in result.stderr
    assert "wrote:" not in result.stdout
    assert live.read_text(encoding="utf-8") == "my policy"


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    ("index", "name", "message"),
    [
        pytest.param(0, "CLAUDE.md", "copy incomplete", id="live-policy"),
        pytest.param(2, "CLAUDE.src.md", "side-by-side copy not written", id="merge-notes"),
    ],
)
def test_policy_create_preserves_concurrent_edits(
    setup_home: dict[str, str], index: int, name: str, message: str
) -> None:
    """A file created after preflight survives the exclusive write attempt."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    prepare = 'printf policy > "$HOME/.claude/CLAUDE.md"\n' if index == 2 else ""
    # the side-by-side copy is an exclusive create, so its write failure is injected into that call
    failing_create = (
        f'python() {{ case "$*" in *" create "*) printf notes > "$HOME/.claude/{name}";; esac\n'
        f'"{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    result = _run(setup_home, _blocks("## Step 12:")[index], prepare + failing_create)
    assert result.returncode != 0
    assert "wrote:" not in result.stdout
    assert message in result.stdout
    assert live.with_name(name).read_bytes() == b"notes"
    assert live.read_bytes() == (b"policy" if index == 2 else b"notes")


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    ("index", "name", "mode"),
    [
        pytest.param(1, "CLAUDE.md", 0o600, id="retain-live-mode"),
        pytest.param(2, "CLAUDE.src.md", 0o644, id="reset-side-mode"),
    ],
)
def test_policy_staging_without_inline_python(setup_home: dict[str, str], index: int, name: str, mode: int) -> None:
    """Run the shipped helper with inline Python disabled and check each destination's mode."""
    dest = Path(setup_home["HOME"]) / ".claude" / name
    dest.write_bytes(b"my policy")
    dest.chmod(0o600)
    prefix = f'umask 022\npython() {{ [ "$2" != "-c" ] || return 42\n"{Path(sys.executable).as_posix()}" "$@"; }}\n'
    result = _run(setup_home, _blocks("## Step 12:")[index], prefix)
    assert result.returncode == 0, result.stderr
    assert dest.read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()
    assert os.name == "nt" or dest.stat().st_mode & 0o777 == mode
    (backup,) = dest.parent.glob(f"{name}.bak-*")
    assert backup.read_bytes() == b"my policy"


@pytest.mark.integration
@_SHELL
def test_claude_explicit_replace_keeps_backup(setup_home: dict[str, str]) -> None:
    """An explicitly selected replacement records the old policy before applying the shipped file."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_text("my policy", encoding="utf-8")
    result = _run(setup_home, _blocks("## Step 12:")[1])
    assert result.returncode == 0, result.stderr
    backups = list(live.parent.glob("CLAUDE.md.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "my policy"
    assert live.read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()


@pytest.mark.integration
@_SHELL
def test_claude_create_keeps_file_written_after_state_check(setup_home: dict[str, str]) -> None:
    """A CLAUDE.md saved while the purge question waited is kept, and the block reports that it now exists.

    The state check prints ``absent`` before the question; the write block decides from the disk, not from that line.
    """
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    checked = _run(setup_home, _blocks("## Step 11:")[0])
    assert checked.stdout.splitlines()[-1] == "  CLAUDE.md: absent"
    live.write_text("my policy", encoding="utf-8")
    result = _run(setup_home, _blocks("## Step 12:")[0])
    assert result.returncode != 0
    assert "CLAUDE.md exists" in result.stdout
    assert "wrote:" not in result.stdout
    assert live.read_text(encoding="utf-8") == "my policy"


@pytest.mark.integration
@_SHELL
def test_claude_create_writes_shipped_file_when_absent(setup_home: dict[str, str]) -> None:
    """A home without CLAUDE.md gets the shipped file byte for byte."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    result = _run(setup_home, _blocks("## Step 12:")[0])
    assert result.returncode == 0, result.stderr
    assert "wrote:" in result.stdout
    assert live.read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()


@pytest.mark.integration
@_SHELL
@_LINK
def test_side_copy_keeps_live_link_dangling(setup_home: dict[str, str]) -> None:
    """Keep an absent policy inactive until the user chooses replacement."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.symlink_to("CLAUDE.src.md")
    result = _run(setup_home, _blocks("## Step 12:")[2])
    assert live.readlink() == Path("CLAUDE.src.md")
    assert not live.exists()
    assert result.returncode != 0
    assert "keep or replace" in result.stdout


@pytest.mark.integration
@_SHELL
@_LINK
def test_side_copy_preserves_linked_live_policy(setup_home: dict[str, str]) -> None:
    """Refreshing a side copy must preserve policy reached through an intermediate link."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    side = live.with_name("CLAUDE.src.md")
    live.symlink_to("custom")
    live.with_name("custom").symlink_to(side.name)
    side.write_bytes(b"custom policy")
    result = _run(setup_home, _blocks("## Step 12:")[2])
    assert live.readlink() == Path("custom")
    assert live.read_bytes() == b"custom policy"
    assert result.returncode != 0
    assert "keep or replace" in result.stdout


@pytest.mark.integration
@_SHELL
@_LINK
def test_policy_backup_survives_cache_purge(setup_home: dict[str, str]) -> None:
    """Replacing a linked policy preserves its bytes after the old plugin version is purged."""
    claude = Path(setup_home["HOME"]) / ".claude"
    old = claude / "plugins/cache/borda-ai-rig/foundry/0.9.0"
    (old / ".claude-plugin").mkdir(parents=True)
    (old / ".claude-plugin/plugin.json").write_bytes(b'{"name":"foundry"}')
    (old / ".orphaned_at").write_bytes(b"1")
    target = old / "CLAUDE.src.md"
    original = b"old policy\r\n"
    target.write_bytes(original)
    live = claude / "CLAUDE.md"
    live.symlink_to(target)

    replaced = _run(setup_home, _blocks("## Step 12:")[1])
    assert replaced.returncode == 0, replaced.stderr
    assert target.read_bytes() == original
    assert live.read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()
    purged = _run(setup_home, _blocks("## Step 11:")[1].replace("<N>", "1"))
    assert purged.returncode == 0, purged.stderr
    assert not old.exists()
    (backup,) = claude.glob("CLAUDE.md.bak-*")
    assert not backup.is_symlink()
    assert backup.read_bytes() == original


@pytest.mark.integration
@_SHELL
@_LINK
def test_claude_dangling_link_is_never_written_through(setup_home: dict[str, str]) -> None:
    """A CLAUDE.md link whose target is missing counts as the user's entry, not as an absent file."""
    home = Path(setup_home["HOME"])
    target = home / "dotfiles-claude.md"
    (home / ".claude/CLAUDE.md").symlink_to(target)
    checked = _run(setup_home, _blocks("## Step 11:")[0])
    assert checked.stdout.splitlines()[-1] == "  CLAUDE.md: diverged"
    result = _run(setup_home, _blocks("## Step 12:")[0])
    assert result.returncode != 0
    assert not target.exists()
    assert "! CLAUDE.md exists now" in result.stdout
    replaced = _run(setup_home, _blocks("## Step 12:")[1])
    assert replaced.returncode == 0, replaced.stderr
    (backup,) = (home / ".claude").glob("CLAUDE.md.bak-*")
    assert backup.is_symlink()
    assert backup.readlink() == target
    assert not target.exists()
    assert (home / ".claude/CLAUDE.md").read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()


@pytest.mark.integration
@_SHELL
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires FIFO support")
def test_purge_avoids_reading_fifo(setup_home: dict[str, str]) -> None:
    """The report must never open a pipe waiting for a writer."""
    os.mkfifo(Path(setup_home["HOME"]) / ".claude/CLAUDE.md")
    result = _run(setup_home, _blocks("## Step 11:")[0], "cmp() { echo unexpected-read; return 1; }\n")
    assert result.returncode == 0
    assert "unexpected-read" not in result.stdout
    assert result.stdout.splitlines()[-1] == "  CLAUDE.md: diverged"


@pytest.mark.integration
@_SHELL
def test_claude_missing_source_stops_setup(setup_home: dict[str, str]) -> None:
    """A plugin root without CLAUDE.src.md fails Step 12 and is never routed to the final report."""
    (Path(setup_home["TEST_INSTALL"]) / "CLAUDE.src.md").unlink()
    result = _run(setup_home, _blocks("## Step 12:")[0])
    assert result.returncode == 1
    assert "! CLAUDE.src.md missing — live file unchanged" in result.stdout
    assert not (Path(setup_home["HOME"]) / ".claude/CLAUDE.md").exists()
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    branch = next(line for line in lines if line.startswith("`absent` or `missing-src`:"))
    assert "stops setup" in branch
    assert "Step 13" in branch
    assert not any(line.startswith("`missing-src`:") for line in lines)


@pytest.mark.integration
@_SHELL
def test_claude_side_by_side_backs_up_edited_copy(setup_home: dict[str, str]) -> None:
    """Merge notes the user kept in an earlier side-by-side copy are saved before that copy is refreshed."""
    side = Path(setup_home["HOME"]) / ".claude/CLAUDE.src.md"
    side.write_text("my merge notes", encoding="utf-8")
    side.chmod(0o600)
    result = _run(setup_home, _blocks("## Step 12:")[2], "umask 022\n")
    assert result.returncode == 0, result.stderr
    (backup,) = side.parent.glob("CLAUDE.src.md.bak-*")
    assert backup.read_text(encoding="utf-8") == "my merge notes"
    assert os.name == "nt" or backup.stat().st_mode & 0o077 == 0
    assert side.read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()
    again = _run(setup_home, _blocks("## Step 12:")[2])
    assert again.returncode == 0, again.stderr
    assert len(list(side.parent.glob("CLAUDE.src.md.bak-*"))) == 1


@pytest.mark.integration
@_SHELL
def test_link_conflict_created_after_scan_is_kept(setup_home: dict[str, str]) -> None:
    """Replace-all covers only the conflicts the question listed, not a file created while it waited."""
    home = Path(setup_home["HOME"])
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.write_text("my protocol", encoding="utf-8")
    rule = home / ".claude/rules/foundry-markdown.md"
    rule.write_text("my rules", encoding="utf-8")
    (home / "foundry-setup-approve-preserve").write_text("false\n", encoding="utf-8")
    (home / "foundry-setup-replace-all-preserve").write_text("true\n", encoding="utf-8")
    result = _run(setup_home, blocks[3])
    assert result.returncode == 0, result.stderr
    assert live.read_text(encoding="utf-8") == "my protocol"
    assert rule.read_text(encoding="utf-8") == "my rules"
    assert "appeared after the conflict scan" in result.stdout


@pytest.mark.integration
@_SHELL
def test_conflict_created_while_the_rules_loop_runs_is_kept(setup_home: dict[str, str]) -> None:
    """Replace-all never overwrites a TEAM_PROTOCOL.md saved after the loop began: each entry re-scans live."""
    home = Path(setup_home["HOME"])
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    (home / "foundry-setup-approve-preserve").write_text("false\n", encoding="utf-8")
    (home / "foundry-setup-replace-all-preserve").write_text("true\n", encoding="utf-8")
    live = home / ".claude/TEAM_PROTOCOL.md"
    save_during_loop = (
        f'REAL_PY="{Path(sys.executable).as_posix()}"\n'
        'python() { "$REAL_PY" "$@"; case "$*" in *" create "*) [ -e "$HOME/.claude/TEAM_PROTOCOL.md" ] || '
        "printf 'my protocol' > \"$HOME/.claude/TEAM_PROTOCOL.md\";; esac; }\n"
    )
    result = _run(setup_home, blocks[3], save_during_loop)
    assert result.returncode == 0, result.stderr
    assert live.read_text(encoding="utf-8") == "my protocol"
    assert not live.is_symlink()
    assert "skipped (appeared after the conflict scan): TEAM_PROTOCOL.md" in result.stdout


@pytest.mark.integration
@_SHELL
@_LINK
def test_side_by_side_replaces_a_link_to_the_live_file(setup_home: dict[str, str]) -> None:
    """A CLAUDE.src.md linking to the live CLAUDE.md is replaced by the shipped copy; the live file keeps its text."""
    claude = Path(setup_home["HOME"]) / ".claude"
    live = claude / "CLAUDE.md"
    live.write_text("my instructions", encoding="utf-8")
    (claude / "CLAUDE.src.md").symlink_to(live)
    result = _run(setup_home, _blocks("## Step 12:")[2])
    assert result.returncode == 0, result.stderr
    assert live.read_text(encoding="utf-8") == "my instructions"
    assert not (claude / "CLAUDE.src.md").is_symlink()
    assert (claude / "CLAUDE.src.md").read_bytes() == (_PLUGIN / "CLAUDE.src.md").read_bytes()


@pytest.mark.integration
@_SHELL
@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs an unreadable file"
)
def test_unreadable_source_leaves_no_claude_file_behind(setup_home: dict[str, str]) -> None:
    """A source that cannot be read stops Step 12 before the destination is created, so no empty file is left."""
    home = Path(setup_home["HOME"])
    source = Path(setup_home["TEST_INSTALL"]) / "CLAUDE.src.md"
    source.chmod(0)
    try:
        result = _run(setup_home, _blocks("## Step 12:")[0])
    finally:
        source.chmod(0o600)
    assert result.returncode == 1
    assert "unreadable" in result.stdout
    assert not (home / ".claude/CLAUDE.md").exists()


@pytest.mark.integration
@_SHELL
@_LINK
@each_link_kind
@pytest.mark.parametrize(
    ("heading", "index", "sentinel"),
    [
        pytest.param("## Setup block", 0, "setup-plugin-root-preserve", id="plugin-root"),
        pytest.param("## Step 8:", 0, "foundry-setup-adv-preserve", id="advisor-model"),
        pytest.param("## Step 10:", 2, "foundry-setup-scan-ok-preserve", id="conflict-scan"),
    ],
)
def test_setup_sentinel_writes_replace_links(
    setup_home: dict[str, str], heading: str, index: int, sentinel: str, plant_link: LinkPlanter
) -> None:
    """A link planted at a predictable sentinel name is replaced by a private file; the linked file keeps its text."""
    home = Path(setup_home["HOME"])
    victim = home / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    planted = home / sentinel
    planted.unlink(missing_ok=True)
    plant_link(victim, planted)
    result = _run(setup_home, _blocks(heading)[index])
    assert result.returncode == 0, result.stdout + result.stderr
    assert victim.read_text(encoding="utf-8") == "keep"
    assert not planted.is_symlink()
    assert not os.path.samefile(planted, victim)


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("skip", [True, False])
def test_link_conflicts_are_preserved_or_backed_up(setup_home: dict[str, str], skip: bool) -> None:
    """Keeping conflicts preserves content; explicit replace saves a backup before linking."""
    home = Path(setup_home["HOME"])
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.write_text("my protocol", encoding="utf-8")
    blocks = _blocks("## Step 10:")
    scan = _run(setup_home, blocks[2])
    assert scan.returncode == 0, scan.stderr
    (home / "foundry-setup-approve-preserve").write_text("false\n", encoding="utf-8")
    (home / "foundry-setup-replace-all-preserve").write_text(str(not skip).lower() + "\n", encoding="utf-8")
    (home / "foundry-setup-skip-conflicts-preserve").write_text(str(skip).lower() + "\n", encoding="utf-8")
    result = _run(setup_home, blocks[3])
    assert result.returncode == 0, result.stderr
    saved = live if skip else next(live.parent.glob("TEAM_PROTOCOL.md.bak-*"))
    assert saved.read_text(encoding="utf-8") == "my protocol"


@pytest.mark.integration
@_SHELL
@_LINK
def test_skip_conflicts_preserves_foreign_symlink(setup_home: dict[str, str]) -> None:
    """Skip all includes a symlink to the user's own protocol, not just regular files."""
    home = Path(setup_home["HOME"])
    original = home / "my-protocol.md"
    original.write_text("my protocol", encoding="utf-8")
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.symlink_to(original)
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    (home / "foundry-setup-skip-conflicts-preserve").write_text("true\n", encoding="utf-8")
    result = _run(setup_home, blocks[3])
    assert result.returncode == 0, result.stderr
    assert live.resolve() == original


@pytest.mark.integration
@_SHELL
def test_link_backup_failure_keeps_live_file(setup_home: dict[str, str]) -> None:
    """A denied protocol backup must not unlink or overwrite the live file."""
    home = Path(setup_home["HOME"])
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.write_text("my protocol", encoding="utf-8")
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    (home / "foundry-setup-approve-preserve").write_text("false\n", encoding="utf-8")
    (home / "foundry-setup-replace-all-preserve").write_text("true\n", encoding="utf-8")
    result = _run(setup_home, blocks[3], "cp() { return 1; }\n")
    assert result.returncode != 0
    assert live.read_text(encoding="utf-8") == "my protocol"


@pytest.mark.integration
@_SHELL
def test_tracked_copy_replacement_archives_sidecar(setup_home: dict[str, str]) -> None:
    """Explicit replacement of a prior fallback copy archives its provenance before creating a new link."""
    home = Path(setup_home["HOME"])
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.write_text("previous copy", encoding="utf-8")
    sidecar = live.parent / ".TEAM_PROTOCOL.md.sourced_from"
    sidecar.write_text("previous/version/TEAM_PROTOCOL.md\n", encoding="utf-8")
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    (home / "foundry-setup-approve-preserve").write_text("false\n", encoding="utf-8")
    (home / "foundry-setup-replace-all-preserve").write_text("true\n", encoding="utf-8")
    result = _run(setup_home, blocks[3])
    assert result.returncode == 0, result.stderr
    archived = list(live.parent.glob(".TEAM_PROTOCOL.md.sourced_from.bak-*"))
    assert len(archived) == 1
    assert archived[0].read_text(encoding="utf-8") == "previous/version/TEAM_PROTOCOL.md\n"
    assert live.read_bytes() == (_PLUGIN / "TEAM_PROTOCOL.md").read_bytes()


@pytest.mark.integration
@_SHELL
def test_setup_does_not_create_global_python_shim(setup_home: dict[str, str]) -> None:
    """Python3-only bootstrap never overwrites a pre-existing user shim."""
    home = Path(setup_home["HOME"])
    shim = home / ".local/bin/python"
    shim.parent.mkdir(parents=True)
    shim.write_text("my shim", encoding="utf-8")
    (home / "project/.git").mkdir()
    prefix = (
        "python() { return 127; }; py() { return 127; }\n"
        f'python3() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    result = _run(setup_home, _blocks("## Setup block")[0], prefix)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — later steps call bare python" in result.stdout
    assert shim.read_text(encoding="utf-8") == "my shim"


@pytest.mark.integration
@_SHELL
def test_setup_settings_backup_failure_stops(setup_home: dict[str, str]) -> None:
    """Setup cannot continue after its initial settings backup failed."""
    (Path(setup_home["HOME"]) / "project/.git").mkdir()
    result = _run(setup_home, _blocks("## Setup block")[0], "cp() { return 1; }\n")
    assert result.returncode != 0
    assert not (Path(setup_home["HOME"]) / "foundry-setup-bak-ts-preserve").exists()


@pytest.mark.integration
@_SHELL
def test_global_setup_runs_outside_repository(setup_home: dict[str, str]) -> None:
    """Global setup reaches a real settings backup without any project repository."""
    result = _run(setup_home, _blocks("## Setup block")[0])
    assert result.returncode == 0, (result.stdout, result.stderr)
    backups = list((Path(setup_home["HOME"]) / ".claude").glob("settings.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == {"theme": "dark"}


@pytest.mark.integration
@_SHELL
def test_hook_cleanup_preserves_mixed_user_hooks(setup_home: dict[str, str]) -> None:
    """Removing stale foundry entries retains user commands and shared matcher metadata."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    user = {"type": "command", "command": "node /my/hooks/task-log.js"}
    foundry = {"type": "command", "command": f'node "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    settings.write_text(
        json.dumps({"theme": "dark", "hooks": {"Stop": [{"matcher": "*", "hooks": [foundry, user]}]}}),
        encoding="utf-8",
    )
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "removed: 1, kept: 1"
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "theme": "dark",
        "hooks": {"Stop": [{"matcher": "*", "hooks": [user]}]},
    }


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("executable", ["echo", "echo node"])
def test_hook_cleanup_preserves_hook_path_in_user_argument(setup_home: dict[str, str], executable: str) -> None:
    """A foundry path passed to an unrelated executable does not establish hook ownership."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    user = {"type": "command", "command": f'{executable} "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    document = {"hooks": {"Stop": [{"hooks": [user]}]}}
    settings.write_text(json.dumps(document), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == document


@pytest.mark.integration
@_SHELL
def test_hook_cleanup_preserves_foreign_cache_like_path(setup_home: dict[str, str]) -> None:
    """A cache-shaped path outside the installed foundry lineage is user-owned."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    foreign = Path(setup_home["HOME"]) / "dotfiles/plugins/cache/other/foundry/1.0/hooks/task-log.js"
    user = {"type": "command", "command": f'node "{foreign.as_posix()}"'}
    document = {"hooks": {"Stop": [{"hooks": [user]}]}}
    settings.write_text(json.dumps(document), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == document


@pytest.mark.integration
@_SHELL
def test_absent_bridge_is_never_enabled(setup_home: dict[str, str]) -> None:
    """No bridge installation means its settings entry is not created even if the writer is invoked."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    original = settings.read_bytes()
    result = _run(setup_home, _blocks("## Step 7:")[1])
    assert result.returncode == 0, result.stderr
    assert settings.read_bytes() == original


@pytest.mark.parametrize(
    ("heading", "branch", "kept"),
    [
        pytest.param("## Step 12:", "`diverged`:", "option (a)", id="global-policy-kept"),
        pytest.param("## Step 10:", "`APPROVE_ALL=true`:", "option b", id="protocol-conflicts-kept"),
        pytest.param("## Step 4:", "`APPROVE_ALL=true`:", "keep", id="custom-statusline-kept"),
        pytest.param("## Step 7:", "`APPROVE_ALL=true`:", "skip", id="bridge-opt-in-required"),
        pytest.param("## Step 8:", "`APPROVE_ALL=true`:", "keep", id="project-model-opt-in-required"),
    ],
)
def test_noninteractive_setup_preserves_user_choices(heading: str, branch: str, kept: str) -> None:
    """The noninteractive branch must select preservation rather than overwrite or scope promotion."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    policy = next(line for line in lines[start:end] if line.startswith(branch))
    assert kept in policy.lower()


@pytest.mark.integration
@_SHELL
def test_purge_unsubstituted_count_stops_before_shell_redirection(setup_home: dict[str, str]) -> None:
    """An unfilled count is rejected explicitly instead of parsed as an input redirect."""
    result = _run(setup_home, _blocks("## Step 11:")[1])
    assert result.returncode != 0
    assert "placeholder" in result.stdout.lower()
    assert "syntax error" not in result.stderr


@pytest.mark.integration
@_SHELL
def test_setup_blocks_when_only_python3_is_available(setup_home: dict[str, str]) -> None:
    """A successful Python3 probe cannot hide the missing bare interpreter used by later steps."""
    setup_home["PATH"] = os.pathsep.join(
        part for part in setup_home["PATH"].split(os.pathsep) if Path(part).resolve() != _PLUGIN / "bin"
    )
    prefix = (
        "python() { return 127; }; py() { return 127; }\n"
        f'python3() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    result = _run(setup_home, _blocks("## Setup block")[0], prefix)
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — later steps call bare python; python3 works but python does not" in result.stdout
    assert "shipped bin/python launcher" in result.stdout
    assert "pending" not in result.stdout
    assert not list((Path(setup_home["HOME"]) / ".claude").glob("settings.json.bak-*"))


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    ("approve", "replace"),
    [
        pytest.param(True, False, id="approve-without-choice"),
        pytest.param(True, True, id="approve-overrides-replace"),
        pytest.param(False, False, id="interactive-without-choice"),
    ],
)
def test_link_conflicts_require_explicit_replacement(setup_home: dict[str, str], approve: bool, replace: bool) -> None:
    """Approve mode and an unanswered interactive gate both preserve listed user files without backups."""
    home = Path(setup_home["HOME"])
    live = home / ".claude/TEAM_PROTOCOL.md"
    live.write_text("my protocol", encoding="utf-8")
    rule = home / ".claude/rules/foundry-markdown.md"
    rule.write_text("my rules", encoding="utf-8")
    (home / "foundry-setup-approve-preserve").write_text(str(approve).lower() + "\n", encoding="utf-8")
    replacement = home / "foundry-setup-replace-all-preserve"
    replacement.write_text("true\n", encoding="utf-8")
    blocks = _blocks("## Step 10:")
    assert _run(setup_home, blocks[2]).returncode == 0
    assert replacement.read_text(encoding="utf-8") == "false\n"
    replacement.write_text(str(replace).lower() + "\n", encoding="utf-8")
    (home / "foundry-setup-skip-conflicts-preserve").unlink()
    result = _run(setup_home, blocks[3])
    assert result.returncode == 0, result.stderr
    assert live.read_text(encoding="utf-8") == "my protocol"
    assert rule.read_text(encoding="utf-8") == "my rules"
    assert not list(live.parent.rglob("*.bak-*"))


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("command", ["node $HOME/.claude/hooks/task-log.js", "node ~/.claude/hooks/task-log.js"])
def test_hook_cleanup_removes_legacy_hook_paths(setup_home: dict[str, str], command: str) -> None:
    """Legacy hooks with shipped basenames are removed after expanding home syntax."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": command}]}]}}), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == {}


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("command", ['echo "a\\"b"', "echo don't"])
def test_hook_cleanup_keeps_unparsable_user_command(setup_home: dict[str, str], command: str) -> None:
    """An unparsable user command survives while its adjacent stale foundry command is removed."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    user = {"command": command}
    stale = {"command": f'node "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [stale, user]}]}}), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == {"hooks": {"Stop": [{"hooks": [user]}]}}


@pytest.mark.integration
@_SHELL
def test_hook_cleanup_skips_non_mapping_hooks(setup_home: dict[str, str]) -> None:
    """A non-mapping hooks value is reported and preserved without failing setup."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    settings.write_text('{"hooks": []}', encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert settings.read_text(encoding="utf-8") == '{"hooks": []}'
    assert "skipped" in result.stdout


@pytest.mark.integration
@_SHELL
def test_hook_cleanup_preserves_non_mapping_entries(setup_home: dict[str, str]) -> None:
    """Unexpected groups and hook entries survive alongside removal of a known stale command."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    stale = {"command": f'node "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    settings.write_text(json.dumps({"hooks": {"Stop": [None, {"hooks": [None, stale]}]}}), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == {"hooks": {"Stop": [None, {"hooks": [None]}]}}


@pytest.mark.integration
@_SHELL
def test_hook_cleanup_preserves_groups_without_hooks(setup_home: dict[str, str]) -> None:
    """Opaque groups retain their exact fields and count as user-owned during cleanup."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    opaque = {"matcher": "*", "custom": 1}
    stale = {"command": f'node "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    settings.write_text(json.dumps({"hooks": {"Stop": [opaque, {"hooks": [stale]}]}}), encoding="utf-8")
    result = _apply_hook_filter(setup_home)
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == {"hooks": {"Stop": [opaque]}}
    assert result.stdout.strip() == "removed: 1, kept: 1"


@pytest.mark.integration
@_SHELL
def test_hook_filter_dry_run_reports_counts_without_writing(setup_home: dict[str, str]) -> None:
    """Classification produces the counts needed by the approval gate without changing settings."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    stale = {"command": f'node "{_PLUGIN.as_posix()}/hooks/task-log.js"'}
    user = {"command": "echo keep"}
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [stale, user]}]}}), encoding="utf-8")
    original = settings.read_bytes()
    assert _run(setup_home, _blocks("## Step 3:")[0]).returncode == 0
    result = _run(setup_home, _blocks("## Step 3:")[1])
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "foundry: 1, user: 1"
    assert settings.read_bytes() == original


def _fence_line(block: str, needle: str) -> str:
    """Return the one command line of a fence that runs the named helper."""
    return next(line for line in block.splitlines() if needle in line)


@pytest.mark.integration
@_SHELL
def test_merged_permissions_block_matches_the_separate_merge_and_copies_the_guide(setup_home: dict[str, str]) -> None:
    """Merging permissions and copying the guide in one block leaves the same settings bytes as the merge alone."""
    home = Path(setup_home["HOME"])
    settings = home / ".claude/settings.json"
    initial = settings.read_bytes()
    block = _blocks("## Step 6:")[-1]
    prefix = f'PLUGIN_ROOT="{_PLUGIN.as_posix()}"\n'
    alone = _run(setup_home, _fence_line(block, "merge_settings_permissions.py"), prefix)
    assert alone.returncode == 0, alone.stderr
    merged_alone = settings.read_bytes()
    settings.write_bytes(initial)
    (home / "project/.git").mkdir()
    together = _run(setup_home, block)
    assert together.returncode == 0, together.stderr
    assert settings.read_bytes() == merged_alone != initial
    assert (home / "project/.claude/permissions-guide.md").read_bytes() == (
        _PLUGIN / "permissions-guide.md"
    ).read_bytes()


@pytest.mark.integration
@_SHELL
def test_failed_permissions_merge_stops_before_the_guide_copy(setup_home: dict[str, str]) -> None:
    """A merge that cannot parse settings leaves them byte-identical and copies no guide."""
    home = Path(setup_home["HOME"])
    settings = home / ".claude/settings.json"
    settings.write_bytes(b"{invalid")
    (home / "project/.git").mkdir()
    result = _run(setup_home, _blocks("## Step 6:")[-1])
    assert result.returncode == 1
    assert result.stdout == "! permissions merge failed — settings.json unchanged\n"
    assert settings.read_bytes() == b"{invalid"
    assert not (home / "project/.claude").exists()


@pytest.mark.integration
@_SHELL
def test_merged_advisor_block_merges_env_before_reading_the_project_model(setup_home: dict[str, str]) -> None:
    """The env defaults are merged and the project advisorModel is published in one block, in that order."""
    home = Path(setup_home["HOME"])
    (home / "project/.claude").mkdir()
    (home / "project/.claude/settings.json").write_text('{"advisorModel":"opus"}', encoding="utf-8")
    result = _run(setup_home, _blocks("## Step 8:")[0])
    assert result.returncode == 0, result.stderr
    assert "ADV=opus" in result.stdout.splitlines()
    assert (home / "foundry-setup-adv-preserve").read_text(encoding="utf-8") == "opus\n"
    merged = json.loads((home / ".claude/settings.json").read_text(encoding="utf-8"))
    assert merged["theme"] == "dark"
    assert "CLAUDE_CODE_ENABLE_TODO_TOOLS" in merged["env"]


@pytest.mark.integration
@_SHELL
def test_failed_env_merge_publishes_no_advisor_model(setup_home: dict[str, str]) -> None:
    """When the env merge fails the block stops before it reads or records the project advisorModel."""
    home = Path(setup_home["HOME"])
    (home / "project/.claude").mkdir()
    (home / "project/.claude/settings.json").write_text('{"advisorModel":"opus"}', encoding="utf-8")
    settings = home / ".claude/settings.json"
    settings.write_bytes(b"{invalid")
    result = _run(setup_home, _blocks("## Step 8:")[0])
    assert result.returncode == 1
    assert result.stdout == "! failed merging env defaults — settings.json unchanged\n"
    assert settings.read_bytes() == b"{invalid"
    assert not (home / "foundry-setup-adv-preserve").exists()


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    ("status_line", "current", "owned"),
    [
        pytest.param(f'node "{_PLUGIN.as_posix()}/hooks/statusline.js"', "0", "0", id="current"),
        pytest.param("echo custom", "1", "1", id="custom"),
        pytest.param(None, "1", "1", id="absent"),
    ],
)
def test_statusline_probe_block_prints_both_results(
    setup_home: dict[str, str], status_line: str | None, current: str, owned: str
) -> None:
    """One call reports whether the status line is current and whether foundry owns it."""
    settings = Path(setup_home["HOME"]) / ".claude/settings.json"
    data = {} if status_line is None else {"statusLine": {"type": "command", "command": status_line}}
    settings.write_text(json.dumps(data), encoding="utf-8")
    original = settings.read_bytes()
    result = _run(setup_home, _blocks("## Step 4:")[0])
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [f"STATUSLINE_CURRENT={current}", f"STATUSLINE_OWNED={owned}"]
    assert settings.read_bytes() == original


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize(
    "state",
    [
        pytest.param("absent", id="absent"),
        pytest.param("identical", id="identical"),
        pytest.param("diverged", id="diverged"),
    ],
)
def test_purge_report_block_prints_the_claude_md_state(setup_home: dict[str, str], state: str) -> None:
    """The purge report block ends with the read-only state of the user's CLAUDE.md."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    if state == "identical":
        shutil.copyfile(_PLUGIN / "CLAUDE.src.md", live)
    elif state == "diverged":
        live.write_text("my policy", encoding="utf-8")
    before = live.read_bytes() if live.exists() else None
    result = _run(setup_home, _blocks("## Step 11:")[0])
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == f"  CLAUDE.md: {state}"
    assert (live.read_bytes() if live.exists() else None) == before


def test_purge_report_precedes_the_claude_md_check_and_keeps_its_exit_status() -> None:
    """A missing CLAUDE.src.md must not hide the purge report, and a failed report stays visible in the exit code."""
    lines = _blocks("## Step 11:")[0].splitlines()
    report = next(i for i, line in enumerate(lines) if "purge_plugin_cache.py" in line)
    missing = next(i for i, line in enumerate(lines) if "missing-src" in line)
    assert "PURGE_REPORT_RC=$?" in lines[report]
    assert report < missing
    assert lines[-1].startswith('exit "$PURGE_REPORT_RC"')
    assert not any(line.lstrip().startswith("exit 1") or "|| { printf" in line for line in lines[report + 1 :])


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("purge_rc", [pytest.param(0, id="report-ok"), pytest.param(3, id="report-failed")])
def test_purge_report_block_reports_a_missing_source_without_replacing_the_purge_exit(
    setup_home: dict[str, str], tmp_path: Path, purge_rc: int
) -> None:
    """A plugin root without CLAUDE.src.md prints `missing-src` last and still exits with the purge report's status."""
    fake_root = tmp_path / "fake-plugin-root"
    fake_root.mkdir()
    (tmp_path / "setup-plugin-root-preserve").write_text(fake_root.as_posix() + "\n", encoding="utf-8")
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_text("my policy", encoding="utf-8")
    purge_stub = f'python() {{ case "$*" in *purge_plugin_cache.py*) echo purge-report; return {purge_rc};; esac; }}\n'
    result = _run(setup_home, _blocks("## Step 11:")[0], prefix=purge_stub)
    assert result.returncode == purge_rc, result.stderr
    assert result.stdout.splitlines() == ["purge-report", "  CLAUDE.md: missing-src"]
    assert live.read_text(encoding="utf-8") == "my policy"


@pytest.mark.integration
@_SHELL
def test_policy_partial_write_stops_setup(setup_home: dict[str, str]) -> None:
    """A failed writer leaving bytes behind cannot select the user-save branch."""
    prefix = (
        'python() { case "$*" in *" create "*) printf partial > "$HOME/.claude/CLAUDE.md"; return 1;; esac\n'
        f'"{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    result = _run(setup_home, _blocks("## Step 12:")[0], prefix)
    assert result.returncode != 0
    assert "copy incomplete" in result.stdout
    assert "exists now" not in result.stdout


@pytest.mark.integration
@_SHELL
@_LINK
@pytest.mark.parametrize("destination", ["CLAUDE.md", "CLAUDE.src.md"])
def test_policy_copy_preserves_link_when_source_disappears(setup_home: dict[str, str], destination: str) -> None:
    """Losing the shipped source after preflight leaves the original link and its referent intact."""
    home = Path(setup_home["HOME"])
    source = Path(setup_home["TEST_INSTALL"]) / "CLAUDE.src.md"
    source.write_bytes(b"shipped")
    live = home / ".claude" / destination
    target = live.with_name("custom")
    target.write_bytes(b"custom policy")
    live.symlink_to(target.name)
    prefix = (
        'python() { case "$*" in *"$TEST_INSTALL/CLAUDE.src.md"*) '
        'mv "$TEST_INSTALL/CLAUDE.src.md" "$HOME/unavailable" || return 1;; esac; '
        f'"{Path(sys.executable).as_posix()}" "$@"; }}\n'
    )
    index = 1 if destination == "CLAUDE.md" else 2
    result = _run(setup_home, _blocks("## Step 12:")[index], prefix)
    assert result.returncode != 0
    assert "wrote:" not in result.stdout
    assert (home / "unavailable").read_bytes() == b"shipped"
    assert live.readlink() == Path(target.name)
    assert live.read_bytes() == target.read_bytes() == b"custom policy"


@pytest.mark.integration
@_SHELL
@_LINK
def test_policy_replacement_preserves_backup_link_target(setup_home: dict[str, str]) -> None:
    """An earlier symlink backup with the same timestamp cannot redirect a later backup."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_bytes(b"policy")
    target = live.with_name("old-target")
    target.write_bytes(b"other policy")
    live.with_name("CLAUDE.md.bak-fixed").symlink_to(target)
    result = _run(setup_home, _blocks("## Step 12:")[1], "date() { echo fixed; }\n")
    assert result.returncode != 0
    assert target.read_bytes() == b"other policy"
    assert live.read_bytes() == b"policy"


@pytest.mark.integration
@_SHELL
@_LINK
def test_merge_backup_collision_preserves_live_policy(setup_home: dict[str, str]) -> None:
    """An existing backup link never receives the user's merge notes."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_bytes(b"policy")
    side = live.with_name("CLAUDE.src.md")
    side.write_bytes(b"notes")
    side.with_name("CLAUDE.src.md.bak-fixed").symlink_to(live)
    result = _run(setup_home, _blocks("## Step 12:")[2], "date() { echo fixed; }\n")
    assert result.returncode != 0
    assert live.read_bytes() == b"policy"
    assert side.read_bytes() == b"notes"


@pytest.mark.integration
@_SHELL
def test_policy_identical_requires_current_comparison(setup_home: dict[str, str]) -> None:
    """Step 12 checks for equality itself and recreates a policy removed during purge."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    shipped = (_PLUGIN / "CLAUDE.src.md").read_bytes()
    live.write_bytes(shipped)
    assert "CLAUDE.md: identical" in _run(setup_home, _blocks("## Step 11:")[0]).stdout
    check = _blocks("## Step 12:")[0]
    assert "already current" in _run(setup_home, check).stdout
    live.unlink()
    assert _run(setup_home, check).returncode == 0
    assert live.read_bytes() == shipped


@pytest.mark.integration
@_SHELL
@pytest.mark.parametrize("model", ["--help", "-"])
def test_advisor_option_values_replace_stale_model(setup_home: dict[str, str], model: str) -> None:
    """Every advisor string reaches the comparison as data."""
    home = Path(setup_home["HOME"])
    settings = home / "project/.claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"advisorModel": model}), encoding="utf-8", newline="\n")
    state = home / "foundry-setup-adv-preserve"
    state.write_bytes(b"stale\n")
    result = _run(setup_home, _blocks("## Step 8:")[0])
    assert result.returncode == 0, result.stderr
    assert state.read_bytes() == model.encode() + b"\n"
    assert _run(setup_home, _blocks("## Step 8:")[1]).returncode == 1
    promotion = _run(setup_home, _blocks("## Step 8:")[2])
    assert promotion.returncode != 0
    assert "advisor model must be" in promotion.stderr
    assert "advisorModel" not in json.loads((home / ".claude/settings.json").read_bytes())


@pytest.mark.integration
@_SHELL
def test_policy_comparison_error_stops_before_divergence(setup_home: dict[str, str]) -> None:
    """A failed comparison cannot authorize a skip or user-choice branch."""
    live = Path(setup_home["HOME"]) / ".claude/CLAUDE.md"
    live.write_bytes(b"policy")
    result = _run(setup_home, _blocks("## Step 12:")[0], "cmp() { return 2; }\n")
    assert result.returncode != 0
    assert "comparison failed" in result.stdout
    assert live.read_bytes() == b"policy"

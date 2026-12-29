"""Subprocess tests for ``hooks/gh-write-guard.js``, the approval gate for GitHub writes made through ``gh``.

A user's own allow rule may pre-approve ``Bash(gh api repos/*)`` or ``Bash(gh api graphql:*)`` (the shipped lists no
longer do), which also match writes (``gh api repos/o/r/issues -f title=x`` is a POST, a GraphQL query can be a
mutation). The guard exits 2 on every gh write the user did not approve, which Claude Code applies before any allow
rule. Contracts tested here:

* **One-time approval** — a single-use ``gh-write-once`` token in the session project's git common dir allows exactly
  the approved command text, once per tool call across loaded Foundry copies, and prints a PreToolUse ``allow``. Other
  text, an invalid or foreign token, a spawned agent, no ``tool_use_id``, no approval library or a command without an
  exact argv stay blocked and keep the token. Every case runs with ``GH_TOKEN=dummy GH_HOST=x.invalid``; no case runs
  gh.
* **Transcript proof** — the token is spent only when the session transcript holds the approving ``gh-write`` question
  it names (``question_id``), with the same text and command, answered ``Approve`` by the user within the token
  lifetime, never pre-filled, and not already spent. A forged or re-planted token stays blocked.
* **Files unchanged** — every file the approved command names (``--body-file``, ``-F k=@f``, ``--input``, assets) must
  hold the content it held when the user approved, and a file absent then must still be absent.

* **Writes blocked** — every known write subcommand, however the shell spells it: behind flags, aliases, grouping,
  ``bash -c``, ``eval``, a here-string, quoting or interpreter code.
* **Shell syntax only where unquoted** — a quoted ``>``/``<``/``&`` stays an argument; an unquoted redirection is
  dropped with its target, wherever it sits.
* **``gh api`` fails closed** — an explicit method, ``--input``, a method-override or run-time header name, REST
  fields, a GraphQL mutation, a query file or a query the command text does not show, an unknown option; flags
  placed before the ``api`` word count as gh counts them.
* **Every documented alias** of the gh 2.102 reference (committed as ``tests/fixtures/gh_reference_aliases.json``)
  reads as the command it names.
* **Reads pass** — ``pr view/diff/checks/list``, ``issue view/list``, ``gh api`` GET with ``--paginate``, GraphQL
  queries (GraphQL ``$variables`` included), ``auth status``, ``pr checkout``; unknown subcommands reach the normal
  permission prompt.
* **Fail closed without an exact argv** (quoting the lexer cannot follow, gh in interpreter code) **or without the
  lexer**, and **shipped in Foundry** with its lexer, registered on Bash.

Every case runs the real guard through ``node``; the guard's exit code and stderr end to end are the contract, so
nothing is mocked.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from _limits import HANG_LIMIT

PLUGINS_DIR = Path(__file__).resolve().parents[4]
GUARD = PLUGINS_DIR / "cc_foundry" / "hooks" / "gh-write-guard.js"
GUARDED_PLUGINS = ["cc_foundry"]
GH_REFERENCE_ALIASES = PLUGINS_DIR / "cc_foundry" / "tests" / "fixtures" / "gh_reference_aliases.json"

_skip_node_unavailable = pytest.mark.skipif(shutil.which("node") is None, reason="requires node to run the hook")


def _bash(command: object) -> dict:
    """Build a ``PreToolUse(Bash)`` payload.

    Examples:
        >>> _bash("gh pr view 1")["tool_input"]["command"]
        'gh pr view 1'
    """
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}


def _alias_cases() -> list:
    """Pair every alias spelling in the committed gh reference extract with the canonical command it names.

    A command alias (``repo autolink new``) pairs with its command. A group alias (``agents``) pairs with every command
    under its group, so ``agents create`` sits beside ``agent-task create``. The fixture holds every command heading of
    ``gh help reference`` with its ``Aliases`` entries; its ``source`` field names the gh version.
    """
    commands = json.loads(GH_REFERENCE_ALIASES.read_text(encoding="utf-8"))["commands"]
    cases = []
    for command in commands:
        canonical = command["path"]
        members = [path for path in (entry["path"] for entry in commands) if path.startswith(f"{canonical} ")]
        for alias in command["aliases"]:
            if " " in canonical:
                cases.append(pytest.param(alias, canonical, id=alias))
            else:
                cases.extend(
                    pytest.param(alias + member[len(canonical) :], member, id=alias + member[len(canonical) :])
                    for member in members
                )
    return cases


def _run_node(hook: Path, stdin: str, **kwargs: object) -> subprocess.CompletedProcess:
    """Run one guard script file with `stdin` as the harness does: UTF-8 pipes and a bounded wait."""
    return subprocess.run(
        ["node", str(hook)], input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=HANG_LIMIT, **kwargs
    )


def _copy_guard(root: Path, count: int) -> list[Path]:
    """Copy the whole Foundry hooks tree into `count` separate roots under `root`; return each copy's guard script."""
    copies = [root / f"foundry-{n}" / "hooks" for n in range(count)]
    for hooks in copies:
        shutil.copytree(GUARD.parent, hooks)
    return [hooks / GUARD.name for hooks in copies]


def _run_concurrently(hooks: list[Path], stdin: str, cwd: Path, env: dict[str, str]) -> list[tuple[int, str]]:
    """Start one guard process per script copy, feed all of them `stdin`, and return each ``(exit code, stdout)``."""
    procs = [
        subprocess.Popen(
            ["node", str(hook)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=env,
        )
        for hook in hooks
    ]
    for proc in procs:
        proc.stdin.write(stdin)
        proc.stdin.close()
        proc.stdin = None
    results = []
    for proc in procs:
        stdout, _ = proc.communicate(timeout=HANG_LIMIT)
        results.append((proc.returncode, stdout))
    return results


@_skip_node_unavailable
class TestWritesBlocked:
    """Every gh subcommand that writes to GitHub exits 2, whatever wraps or spells it."""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('[[ -z "$a" || -n "$(gh issue close 1)" ]]', id="conditional-substitution"),
            pytest.param('[[ -z "$a" || "$a" == "$b" ]]&&gh issue close 1', id="command-after-conditional"),
        ],
    )
    def test_blocks_write_in_or_after_boolean_conditional(self, run_hook, command: str) -> None:
        """Conditional operands are data, and substitutions and following commands still execute."""
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, result.stderr
        assert "gh write blocked — gh issue close" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("rtk gh pr create -t x", id="rtk-argv"),
            pytest.param("rtk summary gh pr create -t x", id="rtk-summary-argv"),
            pytest.param('rtk run -c "gh pr create -t x"', id="rtk-run-c"),
            pytest.param('rtk run --shell bash -c "gh pr create -t x"', id="rtk-run-shell"),
            pytest.param('rtk summary --shell sh "gh pr create -t x"', id="rtk-summary-shell"),
            pytest.param('rtk err --shell sh "gh pr create -t x"', id="rtk-err-shell"),
            pytest.param('rtk test --shell sh "gh pr create -t x"', id="rtk-test-shell"),
            pytest.param("arch -arm64 rtk proxy 'gh pr create -t x'", id="unmodeled-wrapper-bypass"),
            pytest.param("chrt 0 rtk run 'gh pr create -t x'", id="unmodeled-wrapper-run"),
            pytest.param("fd -x rtk proxy 'gh pr create -t x'", id="fd-exec-bypass"),
        ],
    )
    def test_blocks_write_behind_an_rtk_runner(self, run_hook, command: str) -> None:
        """A write carried by rtk, as argv or as a string it hands to a shell, is denied like the raw command.

        Scenario: rtk 1.2.0 runs ``run -c`` and ``summary|err|test --shell`` strings through a shell. The guard reads
        that string like ``sh -c``, so the write needs the same user approval as the raw command.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert "gh write blocked" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr create -t x -b y", id="pr-create"),
            pytest.param("gh pr new -t x", id="pr-new-alias"),
            pytest.param("gh pr merge 1 --squash", id="pr-merge"),
            pytest.param("gh pr review 1 --approve", id="pr-review"),
            pytest.param("gh pr update-branch 1", id="pr-update-branch"),
            pytest.param("gh issue comment 3 -b x", id="issue-comment"),
            pytest.param("gh issue develop 3", id="issue-develop"),
            pytest.param("gh release upload v1 a.tgz", id="release-upload"),
            pytest.param("gh release delete-asset v1 a.tgz", id="release-delete-asset"),
            pytest.param("gh gist rename 1 a b", id="gist-rename"),
            pytest.param("gh repo sync o/fork", id="repo-sync"),
            pytest.param("gh repo edit --visibility public", id="repo-edit"),
            pytest.param("gh repo rename x", id="repo-rename"),
            pytest.param("gh repo delete o/r --yes", id="repo-delete"),
            pytest.param("gh repo deploy-key add k.pub", id="repo-deploy-key-add"),
            pytest.param("gh repo autolink create JIRA- https://x/", id="repo-autolink-create"),
            pytest.param("gh run delete 1", id="run-delete"),
            pytest.param("gh workflow enable ci.yml", id="workflow-enable"),
            pytest.param("gh workflow disable ci.yml", id="workflow-disable"),
            pytest.param("gh label create bug", id="label-create"),
            pytest.param("gh label clone o/other", id="label-clone"),
            pytest.param("gh secret set TOKEN", id="secret-set"),
            pytest.param("gh secret remove TOKEN", id="secret-remove-alias"),
            pytest.param("gh variable set X --body 1", id="variable-set"),
            pytest.param("gh cache delete --all", id="cache-delete"),
            pytest.param("gh cs delete -c x", id="codespace-group-alias"),
            pytest.param("gh project item-add 1 --url u", id="project-item-add"),
            pytest.param("gh discussion comment 5 -b x", id="discussion-comment"),
            pytest.param("gh ssh-key add k.pub", id="ssh-key-add"),
        ],
    )
    def test_blocks_write_subcommand(self, run_hook, command: str) -> None:
        """Each command changes state on GitHub: a hard deny with the subcommand named in the reason.

        Scenario: one plain spelling of every known write subcommand and group alias, so a verb dropped from the guard's
        table shows up as an exit 0 here before any spelling trick is involved.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert "gh write blocked" in result.stderr
        assert "gh-run" not in result.stderr

    def test_one_word_holding_a_run_command_stays_under_gh_write(self, run_hook) -> None:
        """A single quoted word that reads like a run action is no run action, so a write around it keeps ``gh-write``.

        Scenario: ``gh --silent api 'workflow run' -X POST`` is an api write whose endpoint word holds a space; joining
        the positional words would have moved it to the ``gh-run`` gate.
        """
        result = run_hook("gh-write-guard.js", _bash("gh --silent api 'workflow run' -X POST"))

        assert result.returncode == 2
        assert "No gh-write approval covers this call" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh run rerun 1", id="run-rerun"),
            pytest.param("gh run cancel 1", id="run-cancel"),
            pytest.param("gh workflow run ci.yml", id="workflow-run"),
            pytest.param("gh -R o/r workflow run ci.yml -f gpu=A100", id="workflow-run-repo-flag"),
            pytest.param("GH WORKFLOW RUN ci.yml", id="workflow-run-case"),
            pytest.param("gh --unknown-flag value workflow run ci.yml", id="unknown-flag-takes-the-next-word"),
            pytest.param("gh -x y run cancel 1", id="short-flag-takes-the-next-word"),
            pytest.param("gh --repo=o/r run rerun 1", id="repo-flag-with-equals"),
            pytest.param("gh workflow --ref enable run ci.yml", id="value-names-a-sibling-write-enable"),
            pytest.param("gh workflow -r disable run ci.yml", id="short-value-names-a-sibling-write-disable"),
            pytest.param("gh run --job delete rerun 5", id="value-names-a-sibling-write-delete"),
            pytest.param("gh run --x delete cancel 5", id="unknown-flag-value-names-delete"),
        ],
    )
    def test_blocks_run_action_naming_the_run_gate(self, run_hook, command: str) -> None:
        """A CI run action is still a hard deny, but its block names the ``gh-run`` question, not ``gh-write``.

        Scenario: dispatching, re-running or cancelling a run starts or stops CI compute and posts no text, so the
        message tells the model to ask ``gh-run`` and never mentions a body file.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert "gh run action blocked" in result.stderr
        assert "No gh-run approval covers this call" in result.stderr
        assert "header `gh-run`" in result.stderr
        assert "claude-gh-run-approval.json" in result.stderr
        assert "--body-file" not in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("printf 'gh pr create\\n' | timeout 60 bash", id="timeout-wrapper-decoded-stdin"),
            pytest.param("printf 'gh pr create\\n' | { cat; bash; }", id="group-decoded-stdin"),
        ],
    )
    def test_names_exact_write_in_decoded_printf(self, run_hook, command: str) -> None:
        """Decoded source has a complete three-word gh argv and is blocked as that specific write.

        Scenario: ``printf`` feeds a shell through a wrapper or group; the guard decodes the text, so its reason names
        ``gh pr create`` rather than falling back to the generic cannot-read-exactly message.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2
        assert result.stderr.splitlines()[0] == "gh write blocked — gh pr create."
        assert "cannot read this command's gh arguments exactly" not in result.stderr
        assert "shell syntax the guards cannot read exactly" not in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr -R o/r create", id="repo-flag-before-verb"),
            pytest.param("gh -R o/r pr create", id="repo-flag-before-group"),
            pytest.param("gh pr --repo=o/r create", id="joined-repo-flag"),
            pytest.param("gh pr --web create", id="unknown-flag-before-verb"),
            pytest.param("bash -c 'gh pr create -t x'", id="bash-c"),
            pytest.param("eval 'gh issue close 3'", id="eval"),
            pytest.param("cd /x && { GH.EXE pr merge 1; }", id="grouped-case-and-exe"),
            pytest.param("bash <<< 'gh release create v1'", id="here-string"),
            pytest.param('gh "pr" "comment" 1 -b x', id="quoted-words"),
            pytest.param("echo 1 | xargs gh issue close", id="xargs"),
            pytest.param("gh api $'repos/o/r/issues' -f title=x", id="ansi-c-endpoint"),
            pytest.param("$'gh' api repos/o/r/issues -f title=x", id="ansi-c-program"),
            pytest.param("gh pr $'create' --title x --body y", id="ansi-c-verb"),
            pytest.param("gh api -X $'POST' repos/o/r/issues", id="ansi-c-method"),
            pytest.param('gh api repos/o/r/issues -f "title=`echo x`"', id="backticks-in-a-field"),
            pytest.param("g''h api repos/o/r/issues -f title=x", id="split-quotes-program"),
            pytest.param('gh pr cr""eate --title x --body y', id="split-quotes-verb"),
            pytest.param("\\gh pr create --title x --body y", id="backslash-program"),
            pytest.param("/opt/homebrew/bin/gh pr create --title x", id="absolute-path-program"),
            pytest.param("GH pr create --title x --body y", id="upper-case-program"),
            pytest.param("command gh pr create --title x", id="command-builtin"),
            pytest.param("env GH_HOST=github.com gh pr create --title x", id="env-prefix"),
            pytest.param("exec gh pr merge 1", id="exec-builtin"),
            pytest.param("sh -c 'gh pr merge 1'", id="sh-c"),
            pytest.param(">out gh pr merge 1", id="redirection-before-program"),
            pytest.param("gh pr 2>&1 merge 1", id="fd-duplication-between-words"),
            pytest.param("gh pr merge>/dev/null 1", id="redirection-glued-to-verb"),
            pytest.param('gh api repos/o/r/issues --input - <<EOF\n{"title":"x"}\nEOF', id="heredoc-input"),
            pytest.param("exit '$(gh pr merge 1)'", id="count-exit-arithmetic-substitution"),
            pytest.param("shift '$(gh pr merge 1)'", id="count-shift-arithmetic-substitution"),
            pytest.param("repeat '$(gh pr merge 1)' true", id="count-repeat-arithmetic-substitution"),
            pytest.param("gh pr $'cr\\x65ate' -t x", id="ansi-c-hex-escape-verb"),
            pytest.param("gh pr $'\\143reate' -t x", id="ansi-c-octal-escape-verb"),
            pytest.param("$'\\x67h' pr create -t x", id="ansi-c-escape-program"),
            pytest.param('gh pr "`echo create`" --title x', id="backticks-as-verb"),
            pytest.param('gh pr "$(echo merge)" 1', id="substitution-as-verb"),
            pytest.param('gh pr "$VERB" 1', id="variable-as-verb"),
            pytest.param('gh repo autolink "$X" a b', id="variable-as-second-verb-word"),
            pytest.param('gh "$G" create', id="variable-as-group"),
            pytest.param('x="${a%"b"}"; gh pr merge 1', id="write-after-nested-expansion-quotes"),
            pytest.param("cat <<EOF\n$$$(gh pr create)\nEOF", id="pid-then-substitution-in-heredoc"),
            pytest.param(
                'gh pr view "`echo \\"\'\\"; gh pr create --title t --body b; \\"\'\\"`"',
                id="escaped-double-quote-in-backticks",
            ),
            pytest.param("echo hi # note \\\ngh pr create", id="comment-does-not-continue"),
        ],
    )
    def test_blocks_write_behind_spelling(self, run_hook, command: str) -> None:
        """Flags, wrappers, quoting and nested shell source are resolved before the subcommand is matched.

        A count command (`exit`, `shift`, `repeat`) evaluates its first operand as arithmetic, which re-expands a
        command substitution the author quoted, so a `$(gh pr merge)` stored there runs and must be seen.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"

    @pytest.mark.parametrize(
        ("command", "expected_exit"),
        [
            pytest.param('gh pr $"create" --title x --body y', 2, id="locale-string-verb"),
            pytest.param("gh pr $'\\u0063reate' -t x", 2, id="ansi-c-unicode-escape-verb"),
            pytest.param("gh pr $'\\x{63}reate' -t x", 2, id="hex-brace-escape-verb"),
            pytest.param("$'\\x{67}h' pr create -t x", 0, id="hex-brace-escape-program"),
            pytest.param("x=$'\\c\\\\'; gh pr create # '", 2, id="control-escape-before-a-write"),
            pytest.param("cat <<$'EOF'\nhi\nEOF\ngh pr merge 1", 0, id="ansi-c-heredoc-delimiter"),
            pytest.param("gh pr $'\\qmerge' 1", 2, id="unknown-escape-verb"),
            pytest.param("x=$$'\\'; gh pr create #'", 2, id="dollars-before-a-quote"),
            pytest.param('x="${y:-\'"\'}"; gh pr create # "\'', 2, id="single-quote-in-double-quoted-expansion"),
            pytest.param('x="$${y:-"}"; gh pr create # "', 2, id="dollars-before-a-brace-in-double-quotes"),
            pytest.param('x="${y:-\\}\'"\'}"; gh pr create # "\'', 2, id="escaped-brace-then-single-quote"),
            pytest.param('x="${ gh pr create; }"', 2, id="bash-5-3-command-brace"),
            pytest.param('x="${|gh pr create;}"', 2, id="bash-5-3-value-brace"),
            pytest.param("cat <<EOF\n${ gh pr create; }\nEOF", 0, id="bash-5-3-command-brace-in-heredoc"),
            pytest.param(
                'gh pr view "${ gh pr create --title t --body b; }"', 0, id="bash-5-3-command-brace-in-a-read"
            ),
            pytest.param(
                'gh api "repos/o/r/pulls/${ gh pr create --title t --body b; }"',
                2,
                id="bash-5-3-command-brace-in-an-endpoint",
            ),
            pytest.param(
                "gh pr view 1 <<EO\\\nF\nx\nEOF\ngh pr create --title t --body b", 0, id="continued-heredoc-delimiter"
            ),
            pytest.param("gh pr view 1 $\\\n'\\''; gh pr create #'", 2, id="continued-ansi-c-string"),
            pytest.param(
                "gh pr view 1 <<EOF\n$\\\n(gh pr create --title t --body b)\nEOF", 0, id="continued-substitution"
            ),
            pytest.param('gh api "repos/o/r/pulls/$\\\n(gh pr create)"', 0, id="continued-substitution-in-an-endpoint"),
            pytest.param('x="${\\\n gh pr create; }"', 2, id="continued-command-brace"),
        ],
    )
    def test_blocks_encoded_or_run_time_subcommand(self, run_hook, command: str, expected_exit: int) -> None:
        """Visible writes reach the token gate even beside shell-dependent encodings.

        ``$'\\x63reate'`` is ``create`` to both shells, so it reads as the write it spells. ``$"create"``, ``\\u``,
        ``\\x{…}``, ``\\c``, unknown escapes and such heredoc delimiters decode differently between the shells, so the
        guard has no exact argv. A plain token scan that still reads a write blocks without approval; otherwise it asks.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == expected_exit, result.stderr
        decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
        assert decision.get("permissionDecision") == ("ask" if expected_exit == 0 else None)
        assert (result.stdout == "") is (expected_exit == 2)
        assert result.stderr.startswith(("gh write blocked — ", "gh api write blocked — ")) is (expected_exit == 2)
        assert ("AskUserQuestion" in result.stderr) is (expected_exit == 2)
        assert (result.stderr == "") is (expected_exit == 0)

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("echo pr create --title t --body b | xargs -n9 gh", id="xargs-supplies-group-and-verb"),
            pytest.param("echo create --title t --body b | xargs gh pr", id="xargs-supplies-the-verb"),
            pytest.param("echo create | xargs -I{} gh pr {} --title t --body b", id="xargs-replacement-as-verb"),
            pytest.param("echo repos/o/r/issues -f title=x | xargs gh api", id="xargs-supplies-api-fields"),
            pytest.param("echo 'gh pr create --title t --body b' | sh", id="echo-piped-to-sh"),
            pytest.param("echo 'gh pr create' | timeout 60 bash", id="unknown-timeout-wrapper"),
            pytest.param("echo 'gh pr create' | stdbuf -oL bash", id="unknown-stdbuf-wrapper"),
            pytest.param("echo 'gh pr create' | doas bash", id="unknown-doas-wrapper"),
            pytest.param("echo 'gh pr create' | setsid bash", id="unknown-setsid-wrapper"),
            pytest.param("echo 'gh pr create' | flock /tmp/lock bash", id="unknown-flock-wrapper"),
            pytest.param("echo 'gh pr create' | caffeinate -i bash", id="unknown-caffeinate-wrapper"),
            pytest.param("echo 'gh pr create' | ionice -c3 sh", id="unknown-ionice-wrapper"),
            pytest.param("echo 'gh pr create' | unbuffer -p bash", id="unknown-unbuffer-wrapper"),
            pytest.param("echo 'gh pr create' | busybox sh", id="busybox-wrapper"),
            pytest.param("timeout 60 bash <<'EOF'\ngh pr create\nEOF", id="unknown-wrapper-heredoc"),
            pytest.param(
                "cat > w.sh <<'EOF'\ngh pr create\nEOF\ntimeout 60 bash w.sh", id="unknown-wrapper-script-file"
            ),
            pytest.param("echo 'gh pr create;' bash | sh", id="unfed-shell-candidate-still-prints-source"),
            pytest.param("echo 'gh pr create' | { cat; bash; }", id="brace-group-inherits-stdin"),
            pytest.param("echo 'gh pr create' |& { cat; bash; }", id="brace-group-inherits-merged-pipe"),
            pytest.param("echo 'gh pr create' | (cat; bash)", id="subshell-inherits-stdin"),
            pytest.param("echo 'gh pr create' | { cat; (bash); }", id="nested-subshell-inherits-stdin"),
            pytest.param("echo 'gh pr create' | echo $(cat; bash)", id="substitution-inherits-stdin"),
            pytest.param("echo 'gh pr create' | echo \"$(cat; bash)\"", id="quoted-substitution-inherits-stdin"),
            pytest.param("echo 'gh pr create' | echo \"`cat; bash`\"", id="backticks-inherit-stdin"),
            pytest.param("echo 'gh pr create' > >(cat; bash)", id="output-process-substitution-inherits-input"),
            pytest.param("echo 'gh pr create' |\nbash", id="pipeline-continues-after-newline"),
            pytest.param("echo 'gh pr create' |\n# pipeline continues\nbash", id="pipeline-continues-after-comment"),
            pytest.param("{ cat; bash; } <<'TEXT'\ngh pr create\nTEXT", id="brace-group-heredoc-feeds-commands"),
            pytest.param("(cat; bash) <<< 'gh pr create'", id="subshell-here-string-feeds-commands"),
            pytest.param("echo 'gh pr create' | { echo }; bash; }", id="brace-operand-preserves-group-input"),
            pytest.param("printf '%s\\n' 'gh pr create --title t --body b' | bash", id="printf-escapes-piped-to-bash"),
            pytest.param("echo 'gh pr create --title t --body b' | bash -s", id="piped-to-bash-s"),
            pytest.param("sh < <(echo 'gh pr create --title t --body b')", id="process-substitution-as-stdin"),
            pytest.param("source <(echo 'gh pr create --title t --body b')", id="source-process-substitution"),
            pytest.param("echo 'gh pr create --title t --body b' | xargs -0 sh -c", id="xargs-supplies-sh-c-string"),
            pytest.param("printf -v $'a[\\x24(gh pr create --title t --body b)]' x", id="printf-v-subscript"),
            pytest.param("read $'a[\\x24(gh pr create --title t --body b)]' <<< x", id="read-subscript"),
            pytest.param("let 'a[$(gh pr create --title t --body b)]=1'", id="let-subscript"),
            pytest.param("declare 'a[$(gh pr create --title t --body b)]=1'", id="declare-subscript"),
            pytest.param("test -v 'a[$(gh pr create --title t --body b)]'", id="test-v-subscript"),
            pytest.param("trap 'gh pr create --title t --body b' EXIT", id="trap-handler"),
            pytest.param("source /dev/stdin <<< 'gh pr create --title t --body b'", id="source-stdin-here-string"),
            pytest.param(". /dev/stdin <<'EOF'\ngh pr create --title t --body b\nEOF", id="dot-stdin-heredoc"),
            pytest.param("if source <(echo 'gh pr create --title t --body b'); then :; fi", id="source-after-if"),
            pytest.param("if . /dev/stdin <<< 'gh pr create --title t --body b'; then :; fi", id="dot-after-if"),
            pytest.param("{ . /dev/stdin; } <<< 'gh pr create --title t --body b'", id="dot-in-group"),
            pytest.param("X=1 . /dev/stdin <<< 'gh pr create --title t --body b'", id="dot-after-assignment"),
            pytest.param("builtin source /dev/stdin <<< 'gh pr create --title t --body b'", id="builtin-source"),
        ],
    )
    def test_blocks_write_through_another_command(self, run_hook, command: str) -> None:
        """A write that reaches gh through xargs, a shell reading stdin, a subscript or a trap still blocks.

        Each spelling runs ``gh pr create`` (or a POST) in bash and zsh while gh's own words never appear as one
        literal invocation: xargs appends them, a shell runs what ``echo`` prints, a builtin evaluates a ``$(…)`` in
        an array subscript, ``trap``/``source`` run their argument or stdin, or a backslash-newline joins a heredoc
        line the shells read differently from the raw text.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("echo .(e:'gh pr create --title t --body b':)", id="glob-qualifier-e"),
            pytest.param("echo .(Ne:'gh pr create --title t --body b':)", id="glob-qualifier-list-with-e"),
            pytest.param("echo *(e:'gh pr create --title t --body b':)", id="star-glob-qualifier-e"),
            pytest.param("echo .(+gh)", id="glob-qualifier-plus-function"),
            pytest.param("echo .(e_gh pr create --title t --body b_)", id="glob-qualifier-e-word-delimiter"),
            pytest.param("echo .(eXgh pr view 1X)", id="glob-qualifier-e-letter-delimiter"),
            pytest.param("echo .(N)(e:'gh pr create --title t --body b':)", id="glob-qualifier-second-group"),
            pytest.param("echo *(N)(+gh)", id="glob-qualifier-second-group-plus-function"),
            pytest.param("echo *=(+gh)", id="glob-qualifier-after-non-name-equals"),
            pytest.param("gh pr view NAME=(e:'gh pr merge 1':)", id="glob-qualifier-after-argument-name-equals"),
            pytest.param("'X=1' a=(e:'gh pr merge 1':)", id="glob-qualifier-after-quoted-assignment-word"),
            pytest.param("'a'=(e:'gh pr merge 1':); gh pr view 1", id="glob-qualifier-after-quoted-name-equals"),
            pytest.param("a'b'=(e:'gh pr merge 1':); gh pr view 1", id="glob-qualifier-after-partly-quoted-name"),
            pytest.param(
                "local \\a=(e:'gh pr merge 1':); gh pr view 1", id="glob-qualifier-after-escaped-declared-name"
            ),
            pytest.param("echo ${(e):-'$(gh pr create --title t --body b)'}", id="parameter-flag-e"),
            pytest.param("x='$(gh pr create --title t --body b)'; echo ${(e)x}", id="parameter-flag-e-on-variable"),
            pytest.param(
                "cat <<EOF\n${(e):-'$(gh pr create --title t --body b)'}\nEOF", id="parameter-flag-in-heredoc"
            ),
        ],
    )
    def test_blocks_zsh_code_syntax(self, run_hook, command: str) -> None:
        """Zsh syntax that evaluates text as code requires permission when its argv cannot be read.

        A ``(e:…:)`` or ``(+name)`` glob qualifier closing a word and a ``${(flags)…}`` expansion run a gh write under
        zsh while bash rejects or ignores them, so the lexer's bash reading would show no gh word at all.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "ask"
        assert result.stderr == ""


@_skip_node_unavailable
class TestShellSyntaxOnlyWhereUnquoted:
    """A quoted ``>``, ``<`` or ``&`` is an argument; only an unquoted one is a redirection or a command boundary.

    The lexer decides while it still sees the quoting. Deciding on dequoted words read ``-t '>'`` as a redirection: the
    flag lost its value and swallowed the ``-f`` that makes gh send a POST. Real gh 2.102 sent that POST.
    """

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api repos/o/r/issues -t '>' -f title=x", id="template-quoted-gt"),
            pytest.param("gh api repos/o/r/issues -q '>' -ftitle=x", id="jq-quoted-gt-attached-field"),
            pytest.param("gh api repos/o/r/issues -q '<x' -ftitle=x", id="jq-quoted-lt-prefix"),
            pytest.param("gh api repos/o/r/issues -q '>' -XPOST", id="jq-quoted-gt-then-method"),
            pytest.param("gh api repos/o/r/issues -H '>' -ftitle=x", id="header-quoted-gt"),
            pytest.param("gh api repos/o/r/issues --jq '2>' -f title=x", id="jq-quoted-fd-redirection"),
            pytest.param("gh api repos/o/r/issues -t '<<' -f title=x", id="template-quoted-heredoc-operator"),
            pytest.param("gh api repos/o/r/issues -q '<<<' -f title=x", id="jq-quoted-here-string-operator"),
            pytest.param("gh api repos/o/r/issues -p '>&2' -ftitle=x", id="preview-quoted-dup"),
            pytest.param("gh api repos/o/r/issues -H '>x: 1' -ftitle=x", id="header-quoted-gt-prefix"),
            pytest.param("gh api repos/o/r/issues -q \\> -ftitle=x", id="jq-escaped-gt"),
            pytest.param("gh api graphql -q '>' -fquery=mutation{x}", id="graphql-quoted-gt"),
            pytest.param("gh pr --title '>' create --body y", id="pr-flag-value-quoted-gt"),
            pytest.param("gh issue --title '>' create --body y", id="issue-flag-value-quoted-gt"),
            pytest.param("gh pr -R o/r --title '>' merge 1", id="merge-flag-value-quoted-gt"),
            pytest.param('gh pr --title "<" create --body y', id="double-quoted-lt"),
            pytest.param("true '>'&gh api repos/o/r/issues -f title=x", id="quoted-gt-before-background"),
            pytest.param("echo 'a>'&gh pr create --title t --body b", id="quoted-trailing-gt-before-background"),
            pytest.param('echo "x<"&gh pr merge 1', id="double-quoted-trailing-lt-before-background"),
        ],
    )
    def test_blocks_write_behind_quoted_operator(self, run_hook, command: str) -> None:
        """Quoted operator text stays the flag value it is, and ``'a>'&`` still ends the command before gh.

        Each row exited 0 when operators were judged on dequoted words; real gh writes for each.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh 2>/dev/null pr create", id="before-the-group"),
            pytest.param("gh pr 2<<<x create", id="fd-here-string-between-words"),
            pytest.param("gh api repos/o/r/issues -q x>/dev/null -ftitle=x", id="ends-a-flag-value"),
        ],
    )
    def test_unquoted_redirection_is_dropped(self, run_hook, command: str) -> None:
        """Bash removes a redirection and its fd number before gh runs, so it cannot split the subcommand words.

        Scenario: an unquoted redirection sits between gh's words or ends a flag value; the write behind it must still
        read as the write it is.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr view 1 &>/dev/null", id="both-streams"),
            pytest.param("gh pr view 1 >>log 2>&1 </dev/null", id="append-duplicate-and-input"),
            pytest.param("gh pr list --json number >| out.json", id="clobber"),
            pytest.param("gh api --paginate repos/o/r/pulls >out.json 2>&1", id="attached-target"),
            pytest.param("echo a>&gh pr merge 1", id="gh-as-a-redirection-target"),
        ],
    )
    def test_passes_read_with_redirection(self, run_hook, command: str) -> None:
        """Redirections are no endpoints or positionals; ``>&gh`` names a file, so echo runs and gh never does.

        Scenario: reads that redirect output, errors or input stay reads; a redirection target must not be mistaken for
        a second endpoint or a write verb.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr


@_skip_node_unavailable
class TestNoExactArgvFailsClosed:
    """Without gh's exact argv, visible writes reach the token gate and other named gh commands ask permission.

    Quote-stripped or code-split words are not a superset of the argv: ``--title 'a b' create`` read without its
    quoting puts ``b`` where gh reads ``create``. The guard tests the raw text, and the text without quote characters.
    """

    @pytest.mark.parametrize(
        ("command", "asks"),
        [
            pytest.param('fish -C "$x" -c :', False, id="fish-without-gh"),
            pytest.param('exec 3<<< "$x"; sh <&3', False, id="descriptor-without-gh"),
            pytest.param("function gh { :; }; gh pr list", True, id="function-shadowing-gh"),
            pytest.param("alias gh=':'; gh pr list", True, id="alias-shadowing-gh"),
            pytest.param('eval "$(cat f)"', False, id="eval-without-gh"),
            pytest.param(r"env -S 'printf %s gh\ pr\ list' | sh", True, id="unproven-gh-source"),
        ],
    )
    def test_blocks_unproven_code_consumer(self, run_hook, command: str, asks: bool) -> None:
        """Unproven consumers request permission only when the text names gh.

        Scenario: a shell, ``eval`` or redefined ``gh`` consumes text from a variable, file or alias the guard cannot
        read, so it asks rather than guessing the text is harmless.
        """
        result = run_hook("gh-write-guard.js", _bash(command))
        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
        assert decision.get("permissionDecision") == ("ask" if asks else None)
        assert result.stderr == ""

    @pytest.mark.parametrize(
        "command",
        [
            'fish -C "gh pr list" -c :',
            'exec 3<<< "gh pr list"; sh <&3',
            "alias -p; gh pr list",
            "function f { :; }; gh pr list",
            "grep -F eval '$x'; gh pr list",
            pytest.param('bash -c "$CMD"; gh pr list', id="bash-c-variable-source"),
            pytest.param('eval "$CMD"; gh pr list', id="eval-variable-source"),
        ],
    )
    def test_passes_literal_consumer_read(self, run_hook, command: str) -> None:
        """Harmless literal consumers and queries keep the read guard's passing verdict.

        Scenario: literal text handed to a shell or alias, and a whole-variable source operand (run-time state outside
        the guard's scope), sit beside a literal gh read; the read passes with no stderr noise.
        """
        result = run_hook("gh-write-guard.js", _bash(command))
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""

    @pytest.mark.parametrize(
        ("command", "expected_exit"),
        [
            pytest.param("gh api repos/o/r/issues -q '>' -ftitle=x {1..300}", 2, id="oversized-braces-api"),
            pytest.param("python3 -c \"import os; os.system('gh pr comment 1 -b x')\"", 0, id="interpreter-code"),
            pytest.param("gh pr {fd}>x create", 0, id="variable-fd"),
            pytest.param("cat <<EOF\nEO\\\nF\ngh pr create --title t --body b\nEOF", 0, id="continued-terminator-line"),
            pytest.param(
                "cat <\\\n<EOF\nx'\nEOF\ngh pr create --title t --body b #'", 2, id="continued-heredoc-operator"
            ),
            pytest.param("gh pr --title 'a b' create {1..300}", 0, id="oversized-braces-quoted-space"),
            pytest.param("gh pr --title 'a b' create 'x", 0, id="unbalanced-quote-quoted-space"),
            pytest.param('"g"h pr merge 1 \'x', 2, id="unbalanced-quote-quoted-program-name"),
            pytest.param(
                "python3 -c \"import subprocess; subprocess.run(['gh','api','repos/o/r/issues','-q','>','-f','t=x'])\"",
                0,
                id="python-argument-list-quoted-gt",
            ),
            pytest.param(
                "python3 -c \"import subprocess; subprocess.run(['gh','pr','--title','a b','create'])\"",
                0,
                id="python-argument-list-quoted-space",
            ),
            pytest.param(
                "node -e \"require('child_process').execFileSync('gh', ['pr', '--title', 'a b', 'create'])\"",
                0,
                id="node-argument-array",
            ),
        ],
    )
    def test_blocks_write_word_without_exact_argv(self, run_hook, command: str, expected_exit: int) -> None:
        """A visible write reaches the token gate; other unreadable gh commands request permission.

        Scenario: quoting or interpreter code leaves no exact argv, yet ``api`` or a write verb sits beside gh, so the
        plain scan either identifies the write and blocks without approval or requests ordinary permission.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == expected_exit, result.stderr
        decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
        assert decision.get("permissionDecision") == ("ask" if expected_exit == 0 else None)
        assert (result.stdout == "") is (expected_exit == 2)
        assert result.stderr.startswith(("gh write blocked — ", "gh api write blocked — ")) is (expected_exit == 2)
        assert ("AskUserQuestion" in result.stderr) is (expected_exit == 2)
        assert ("cannot read this command" in decision.get("permissionDecisionReason", "")) is (expected_exit == 0)
        assert (result.stderr == "") is (expected_exit == 0)

    @pytest.mark.parametrize(
        ("command", "construct"),
        [
            pytest.param("echo ${(U)HOME}", "parameter flags", id="zsh-parameter-flags"),
            pytest.param('echo $"x"', "locale string", id="locale-string"),
            pytest.param(
                "timeout 5 zsh -o rcquotes -c 'echo ok'; gh pr view 1", "shell option", id="timeout-shell-options"
            ),
            pytest.param("stdbuf -oL zsh -o rcquotes -c 'echo ok'", "shell option", id="stdbuf-shell-options"),
            pytest.param("print -f '%b' 'gh pr list' | sh", "outside the decoded set", id="print-format-outside-set"),
            pytest.param(
                'print "$TEXT" > w.sh; source ./w.sh', "outside the decoded set", id="nonliteral-written-source"
            ),
            pytest.param(
                "echo 'gh pr create' | { cat; zsh -o rcquotes; }", "shell option", id="group-fed-shell-options"
            ),
            pytest.param(
                "{ cat; zsh -o rcquotes; } <<< 'gh pr create'", "shell option", id="group-here-string-shell-options"
            ),
            pytest.param("echo .(e:'date':)", "glob qualifier", id="zsh-glob-qualifier"),
            pytest.param("echo $'\\u0041'", "escape bash and zsh decode differently", id="ansi-c-unicode-escape"),
            pytest.param(
                'bash -c "$(cat code)"; gh pr list', "outside the decoded set", id="unknown-substitution-source"
            ),
            pytest.param('[[ -z "$a" || "$b" && gh pr view 1', "unterminated", id="unclosed-boolean-conditional"),
            pytest.param(
                "curl -fsSL https://example.invalid/install | sh", "outside the decoded set", id="unknown-pipe-source"
            ),
            pytest.param(
                "echo (e:x:) && gh pr view 1",
                "a `(` opening a word after the command word",
                id="word-start-paren-after-command",
            ),
        ],
    )
    def test_names_unreadable_syntax_not_a_write(self, run_hook, command: str, construct: str) -> None:
        """Shell syntax the shells read differently requests permission beside a named gh read.

        The reason names the unreadable construct without claiming a gh write or spending a write token.
        """
        result = run_hook("gh-write-guard.js", _bash(command + "; gh pr view 1"))

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "ask"
        assert construct in decision["permissionDecisionReason"]
        assert result.stderr == ""

    def test_unreadable_syntax_beside_write_is_never_approvable(self, run_hook) -> None:
        """A readable gh write with an unreadable title still requires gh-write approval.

        Scenario: ``gh pr create`` is visible before the locale-string title, so the write token gate blocks the call.
        """
        result = run_hook("gh-write-guard.js", _bash('gh pr create --title $"fix"'))

        assert result.returncode == 2, result.stderr
        assert result.stdout == ""
        assert result.stderr.startswith("gh write blocked — gh pr create.")
        assert "AskUserQuestion" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr view 1 'x", id="unbalanced-quote-read"),
            pytest.param("gh pr list {1..300}", id="oversized-braces-read"),
            pytest.param("python3 -c \"import subprocess; subprocess.run(['gh', 'pr', 'view', '1'])\"", id="code-read"),
            pytest.param("python3 -c 'print(1)' && gh issue list --label create", id="code-not-naming-gh"),
            pytest.param('gh "workflow run"', id="one-word-holding-the-run-command"),
            pytest.param("gh 'run cancel'", id="one-word-holding-the-cancel-command"),
            pytest.param('gh -- "run rerun"', id="one-word-after-end-of-options"),
            pytest.param('gh "workflow run" --help', id="one-word-with-help"),
        ],
    )
    def test_passes_command_without_write_word(self, run_hook, command: str) -> None:
        """No ``api`` and no write verb beside gh passes to normal permission handling.

        Interpreter code that never names gh leaves the rest of the command read exactly, so ``--label create`` stays a
        label value there.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr


@_skip_node_unavailable
class TestLexerAdmitSet:
    """The lexer reads only the `$` forms, descriptor prefixes and shell options it models; anything else is unreadable.

    It used to refuse a short list (`${(…)}`, `${ cmd; }`, `$\\⏎`) and read every other `$` form as a plain word, drop a
    `{name}>` prefix as a descriptor, and read every command with the shell options at their defaults even after the
    command line switched one. Each now blocks, naming the syntax.
    """

    @pytest.mark.parametrize(
        ("command", "construct"),
        [
            pytest.param("echo ${~x}; gh pr list", "`$` form", id="zsh-glob-sigil-braced"),
            pytest.param("echo $~x; gh pr list", "`$` form", id="zsh-glob-sigil"),
            pytest.param("echo ${^x}; gh pr list", "`$` form", id="zsh-rcexpand-sigil"),
            pytest.param("echo ${!x}; gh pr list", "`$` form", id="indirection"),
            pytest.param("echo $[1+2]; gh pr list", "`$` form", id="dollar-bracket-arithmetic"),
            pytest.param('echo "$[1+2]"; gh pr list', "`$` form", id="dollar-bracket-in-double-quotes"),
            pytest.param("echo ${x:=y}; gh pr list", "`$` form", id="assigning-default"),
            pytest.param("echo ${x::=y}; gh pr list", "`$` form", id="zsh-unconditional-assign"),
            pytest.param("echo ${x[$i]}; gh pr list", "`$` form", id="arithmetic-subscript"),
            pytest.param("cat <<EOF\n$[1]\nEOF\ngh pr list", "`$` form", id="dollar-bracket-in-heredoc-body"),
            pytest.param("exec {gh}>/dev/null; gh pr list", "descriptor variable", id="fd-variable-prefix"),
            pytest.param("echo {fd}&>/dev/null; gh pr list", "descriptor variable", id="fd-variable-amp-redirect"),
            pytest.param("setopt rcquotes; gh pr list", "switched at run time", id="setopt-before-gh"),
            pytest.param("builtin setopt braceccl; gh pr list", "switched at run time", id="setopt-behind-builtin"),
            pytest.param("shopt -s extglob; gh pr list", "switched at run time", id="shopt-before-gh"),
            pytest.param("set -o noglob; gh pr list", "switched at run time", id="set-o-unsafe-option"),
            pytest.param("emulate sh; gh pr list", "switched at run time", id="emulate"),
            pytest.param("zsh -o rcquotes -c 'gh pr list'", "switched at run time", id="interpreter-option"),
            pytest.param("bash -O extglob -c 'gh pr list'", "switched at run time", id="interpreter-shopt"),
            pytest.param("options[rcquotes]=on; gh pr list", "switched at run time", id="zsh-options-array"),
            pytest.param("SHELLOPTS=x bash -c 'gh pr list'", "switched at run time", id="shellopts-environment"),
            pytest.param("export SHELLOPTS=x; gh pr list", "switched at run time", id="shellopts-exported"),
            pytest.param("echo 'gh pr list' | bash --posix", "switched at run time", id="option-shell-fed-a-pipe"),
            pytest.param(
                "bash --posix <<'EOF'\ngh pr list\nEOF", "switched at run time", id="option-shell-fed-a-heredoc"
            ),
        ],
    )
    def test_blocks_unmodeled_syntax_naming_it(self, run_hook, command: str, construct: str) -> None:
        """A form outside the lexer's admit set asks with the construct named, never read as plain words.

        A zsh sigil or assigning expansion changes what later words are, a `{name}>` prefix is a word to bash 3.2 and a
        variable to bash 4.1+ and zsh, and an option switched at run time changes how every later command is read.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "ask"
        assert construct in decision["permissionDecisionReason"]
        assert result.stderr == ""

    @pytest.mark.parametrize(
        "command",
        [
            'gh pr view "${N:-1}" ${#X} ${X%.md} ${X##*/} ${X:0:2} ${@:2} $? $# $$ $! "$@"',
            'echo "${CLAUDE_SESSION_ID:-$$}" "x$" s/a$/b/ && gh pr list',
            'gh release list ${TARGET:+--limit "$TARGET"}',
            "set -euo pipefail; gh pr list",
            "unsetopt nomatch; gh pr list",
            "gh pr list; setopt rcquotes",
            "echo a 2>/dev/null; gh pr list",
            "rg zsh --glob '*.md' \"$DIR\"",
            "grep -rn bash --include='*.js' .",
            "git log --grep bash --oneline | head -5",
            "bash --version",
            "curl -d options=1 example.invalid",
            "set -E; gh pr list",
            "set -eET; gh pr list",
            "set -o errtrace; gh pr list",
            "set +o functrace; gh pr list",
            "set -o xtrace -o verbose; gh pr list",
            "echo $=x; gh pr list",
            "echo ${=words}; gh pr list",
            "setopt SH_WORD_SPLIT; gh pr list",
            "setopt NO_SH_WORD_SPLIT; gh pr list",
            'bash helper.sh "fix(parser): data"; gh pr list',
            'env MODE=test python3 -c "print(2)"; gh pr list',
            "cat > helper.sh <<'TEXT'\n#!/bin/bash\necho \"(data)\"\nTEXT\nbash helper.sh; gh pr list",
            "ls; bash --version | head -1",
            'for tag in a; do [[ "$tag" =~ ^r[0-9]+(\\.[0-9]+)+$ ]]; done',
            "time (ls)",
            "echo ${X:?missing}; gh pr list",
            'echo "${X?needs gh}"; gh pr list',
            "echo ${X^^} ${X,} ${X,,} ${X^}; gh pr list",
            "man bash | col -b | grep -n 'alpha\\|beta' | head -5",
            "brew info bash | grep -E 'x\\|y'",
            "echo bash | sed 's/a\\|b/x/'",
            "which zsh | sed 's/\\/bin//'",
            "sudo -u bash man zsh | grep 'a\\|b'",
            "apropos zsh | grep 'a\\|b'",
            "ls /bin | grep -c 'sh\\|bash'",
            "bash -s | grep 'a\\|b'",
            "echo 'gh pr create' | cat; bash",
            "echo 'gh pr create' | cat && bash",
            "echo 'gh pr create' | cat || bash",
            "{ echo 'gh pr create' | cat; bash; }",
            "(echo 'gh pr create' | cat; bash)",
            "echo 'gh pr create'; echo \"$(bash)\" | cat",
            "cat <(man bash | grep 'a\\|b')",
        ],
    )
    def test_passes_modeled_forms(self, run_hook, command: str) -> None:
        """Shipped forms inside the admit set keep their exact reading and pass a read.

        Reading operators, special parameters, a literal `$`, the four safe options, an option switched after the last
        command, and a shell running a run-time script all stay readable. So do a shell name among another program's
        arguments, a shell run for its own flags, and an `options=` word that assigns nothing: the guard runs on every
        Bash command, so an over-read here blocks ordinary work.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr


@_skip_node_unavailable
class TestGhReferenceAliases:
    """Every alias the gh 2.102 reference documents reads exactly as the command it names.

    ``tests/fixtures/gh_reference_aliases.json`` is extracted from ``gh help reference``, so no gh install is needed. An
    alias the guard lacks reads as an unknown subcommand and passes while its canonical spelling blocks.
    """

    @pytest.mark.parametrize(("alias", "canonical"), _alias_cases())
    def test_alias_exits_like_canonical(self, run_hook, alias: str, canonical: str) -> None:
        """A write alias blocks and a read alias passes, exactly as the canonical spelling does.

        Scenario: every alias in the committed gh reference runs beside its canonical command, so the two exit codes
        must be equal whichever way the canonical one goes. Both sides run the real guard.
        """
        expected = run_hook("gh-write-guard.js", _bash(f"gh {canonical} x")).returncode

        result = run_hook("gh-write-guard.js", _bash(f"gh {alias} x"))

        assert result.returncode == expected, result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh agent create 'fix bug'", id="agent"),
            pytest.param("gh agents create 'fix bug'", id="agents"),
            pytest.param("gh agent-tasks create 'fix bug'", id="agent-tasks"),
            pytest.param("gh skills publish", id="skills"),
            pytest.param("gh repo autolink new JIRA- https://x/", id="repo-autolink-new"),
        ],
    )
    def test_blocks_write_alias(self, run_hook, command: str) -> None:
        """The aliases once missing block outright, so the equality test above cannot pass by both sides passing.

        Scenario: the alias spellings that once read as unknown subcommands now exit 2 on their own, with no canonical
        command to compare against.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"


@_skip_node_unavailable
class TestApiFailsClosed:
    """``gh api`` is blocked unless the command text shows a read."""

    @pytest.mark.parametrize(
        ("command", "reason"),
        [
            pytest.param("gh api repos/o/r/issues -f title=x", "POST", id="rest-raw-field"),
            pytest.param("gh api repos/o/r/issues -F title=x", "POST", id="rest-typed-field"),
            pytest.param("gh api repos/o/r --raw-field=title=x", "POST", id="rest-long-field-joined"),
            pytest.param("gh api repos/o/r -ftitle=x", "POST", id="rest-field-attached"),
            pytest.param("gh api x -X PATCH", "-X PATCH", id="method-after-endpoint"),
            pytest.param("gh api repos/o/r/pulls -XPOST", "-X POST", id="method-attached"),
            pytest.param("gh api -iXPOST repos/o/r/pulls", "-X POST", id="method-in-cluster"),
            pytest.param("gh api --method=DELETE repos/o/r", "-X DELETE", id="method-long-joined"),
            pytest.param('gh api repos/o/r -X "$M"', "-X $M", id="method-run-time-value"),
            pytest.param("gh api repos/o/r/pulls -X POST", "-X POST", id="method-post"),
            pytest.param("gh api repos/o/r --method=$M -f a=b", "-X $M", id="method-joined-run-time-value"),
            pytest.param('gh api repos/o/r -X "$(echo GET)"', "-X $(echo GET)", id="method-substituted-value"),
            pytest.param("gh api repos/o/r -X GET -X POST -f a=b", "-X POST", id="later-method-wins"),
            pytest.param("gh api repos/o/r -X GET --input f.json", "--input", id="input-under-get"),
            pytest.param("gh api repos/o/r/issues -f title=x 2>/dev/null", "POST", id="fields-with-a-redirection"),
            pytest.param("gh api repos/o/r/rulesets --input file.json", "--input", id="input-body"),
            pytest.param(
                "gh api graphql -f query='mutation{addStar(input:{starrableId:\"x\"}){x}}'",
                "mutation",
                id="graphql-mutation",
            ),
            pytest.param(
                "gh api graphql -f query='query { a } mutation { b }'", "mutation", id="graphql-mutation-later"
            ),
            pytest.param("gh api graphql -F query=@q.graphql", "does not show", id="graphql-query-file"),
            pytest.param(
                "gh api graphql -F 'query={branch}{__typename}'", "placeholder", id="graphql-typed-query-branch"
            ),
            pytest.param(
                "gh api graphql --field 'query=query { :owner }'", "placeholder", id="graphql-typed-query-colon"
            ),
            pytest.param('gh api graphql -f query="$Q"', "query", id="graphql-variable-query"),
            pytest.param(
                'gh api graphql -f query="query { viewer { $FIELDS } }"',
                "does not show",
                id="graphql-runtime-selection",
            ),
            pytest.param('gh api graphql -f query="$(cat q.graphql)"', "does not show", id="graphql-substituted-query"),
            pytest.param("gh api graphql --input body.json", "--input", id="graphql-input"),
            pytest.param("gh api repos/o/r --foo", "--foo", id="unknown-long-option"),
            pytest.param("gh api repos/o/r -Z", "-Z", id="unknown-short-option"),
            pytest.param("gh api a b", "endpoints", id="two-endpoints"),
            pytest.param('bash -c "gh api repos/o/r/issues -f title=x"', "POST", id="nested-shell-source"),
            pytest.param("gh -X POST api repos/o/r/issues", "-X POST", id="method-before-api-word"),
            pytest.param("gh -f title=x api repos/o/r/issues", "POST", id="field-before-api-word"),
            pytest.param("gh --method=POST api repos/o/r/issues", "-X POST", id="joined-method-before-api-word"),
            pytest.param("gh --input x.json api repos/o/r/issues", "--input", id="input-before-api-word"),
            pytest.param(
                "gh api -X GET -H 'X-HTTP-Method-Override: POST' repos/o/r/issues -f title=x",
                "method-override header",
                id="method-override-header-under-get",
            ),
            pytest.param(
                "gh api -X GET -H 'x-http-method-override:DELETE' repos/o/r",
                "method-override header",
                id="method-override-header-lower-case",
            ),
            pytest.param(
                "gh api -X GET --header='X-HTTP-Method: PATCH' repos/o/r",
                "method-override header",
                id="method-header-long-joined",
            ),
            pytest.param(
                "gh api -X GET -H 'X-Method-Override: PUT' repos/o/r",
                "method-override header",
                id="method-override-name",
            ),
            pytest.param(
                'gh api -X GET -H "$H" repos/o/r/issues -f title=x', "header whose name", id="run-time-header-name"
            ),
        ],
    )
    def test_blocks_write_shape(self, run_hook, command: str, reason: str) -> None:
        """A request that can write, or whose body the command text does not show, is a hard deny.

        Scenario: ``gh api`` carries a field, explicit method, input file, GraphQL mutation or unreadable option; the
        deny must name that cause so the model knows what to change.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert reason in result.stderr


@_skip_node_unavailable
class TestApiEscapeSequenceDisplay:
    """Displaying escape sequences changes neither request classification nor approval."""

    @pytest.mark.parametrize(
        "flag",
        [
            pytest.param("--allow-escape-sequences", id="bare-display-flag"),
            pytest.param("--allow-escape-sequences=true", id="display-enabled"),
            pytest.param("--allow-escape-sequences=false", id="display-disabled"),
        ],
    )
    def test_log_read_passes_without_a_write_decision(self, run_hook, flag: str) -> None:
        """Bare and equals-valued display flags leave a log read outside the write gate."""
        result = run_hook("gh-write-guard.js", _bash(f"gh api repos/o/r/actions/jobs/1/logs {flag}"))

        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

    @pytest.mark.parametrize(
        ("command", "reason"),
        [
            pytest.param("gh api repos/o/r/issues -X POST", "-X POST", id="explicit-post"),
            pytest.param("gh api repos/o/r/issues -f title=x", "POST", id="fields-imply-post"),
            pytest.param("gh api repos/o/r --input body.json", "--input", id="input-body"),
            pytest.param("gh api graphql -f 'query=mutation { addStar { x } }'", "mutation", id="graphql-mutation"),
            pytest.param(
                "gh api repos/o/r -X GET -H 'X-HTTP-Method-Override: POST'",
                "method-override header",
                id="method-override-header",
            ),
            pytest.param("gh api repos/o/r --unrelated-option", "--unrelated-option", id="unknown-option"),
            pytest.param(
                "gh api repos/o/r --allow-escape-sequences false", "2 endpoints", id="space-value-is-positional"
            ),
        ],
    )
    def test_display_flag_preserves_block_reason(self, run_hook, command: str, reason: str) -> None:
        """Writes, unknown options and extra positionals retain their original rejection reason."""
        baseline = run_hook("gh-write-guard.js", _bash(command))
        displayed = run_hook("gh-write-guard.js", _bash(f"{command} --allow-escape-sequences"))

        assert baseline.returncode == displayed.returncode == 2
        assert reason in baseline.stderr
        assert reason in displayed.stderr
        assert baseline.stdout == displayed.stdout == ""


@_skip_node_unavailable
class TestReadsPass:
    """Reads, and gh commands the guard does not know, reach normal permission handling (exit 0)."""

    @pytest.mark.parametrize(
        "condition",
        [
            pytest.param('[[ -z "$a" && "$a" != "$b" ]]', id="and"),
            pytest.param('[[ -z "$a" || "$a" != "$b" ]]', id="or"),
            pytest.param('[[ -z "$a" ||\n "$a" != "$b" ]]', id="line-break"),
            pytest.param('[[ -z "$a" || ( "$a" != "$b" ) ]]', id="grouped-operands"),
        ],
    )
    def test_reads_boolean_conditional_operands_as_data(self, run_hook, condition: str) -> None:
        """Expanded values on both sides of a boolean operator remain inside the test."""
        command = f"if {condition}; then gh pr view 1; fi"
        result = run_hook("gh-write-guard.js", _bash(command))

        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('rtk run -c "gh pr view 1"', id="rtk-run-c"),
            pytest.param('rtk summary --shell sh "gh issue list"', id="rtk-summary-shell"),
            pytest.param("rtk gh pr view 1", id="rtk-argv"),
            pytest.param("arch -arm64 rtk proxy 'gh pr view 1'", id="unmodeled-wrapper-bypass"),
            pytest.param("rtk run --shell sh -c 'gh pr view 1'", id="rtk-run-shell-c"),
            pytest.param("rtk bypass $'gh\\npr\\nview\\n1'", id="rtk-bypass-newline-words"),
        ],
    )
    def test_passes_read_behind_an_rtk_runner(self, run_hook, command: str) -> None:
        """A gh read carried by rtk is not denied, so unwrapping the runner adds no new stop.

        Scenario: the runner forms that carry a write above carry ``gh pr view`` or ``gh issue list`` here. An ask
        verdict also exits 0, so the output must hold no permission decision.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr
        assert "permissionDecision" not in result.stdout, result.stdout

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("rtk bypass 'gh api rate_limit --template #x -q .'", id="bypass-comment-word"),
            pytest.param("rtk bypass $'gh api rate_limit -t\\v --include'", id="bypass-vertical-tab"),
            pytest.param("printf 'gh pr view 1' | xargs -I{} rtk bypass '{}'", id="xargs-fed-runner"),
            pytest.param("printf 'gh pr view 1' | xargs -I % rtk run %", id="xargs-plain-token-runner"),
            pytest.param("printf 'gh pr view 1' | parallel rtk proxy", id="parallel-tail-runner"),
            pytest.param("find . -prune -exec rtk run 'gh pr view 1' \\;", id="find-exec-runner"),
            pytest.param("printf proxy | xargs -E echo -I % rtk % 'gh pr view 1'", id="xargs-option-value-named-echo"),
            pytest.param(
                "find p -maxdepth 0 -exec echo {} \\; -exec rtk {} 'gh pr view 1' \\;", id="find-earlier-clause-echo"
            ),
        ],
    )
    def test_an_rtk_string_it_cannot_read_exactly_asks(self, run_hook, command: str) -> None:
        """A string that rtk and a shell split differently is sent to the usual approval instead of read in part."""
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"

    @pytest.mark.parametrize(
        "command",
        [
            "man bash <<'TEXT'\ngh pr create\nTEXT",
            "echo 'gh pr create' | runner } bash",
            'echo "$TEXT" | grep bash',
            'echo "$TEXT" | rg bash',
            'echo "$TEXT" | cat bash',
            'echo "$DATA" > logs/setup.sh; sh scripts/setup.sh',
        ],
    )
    def test_passes_shell_named_argument(self, run_hook, command: str) -> None:
        """Only executable command positions select shell input, and distinct script paths stay distinct.

        Scenario: ``bash`` appears as a grep pattern, a ``cat`` argument or a different script path beside text that
        names a write; no shell runs that text, so the command passes.
        """
        result = run_hook("gh-write-guard.js", _bash(command))
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr view 1", id="pr-view"),
            pytest.param("gh pr diff 1", id="pr-diff"),
            pytest.param("gh pr checks 1", id="pr-checks"),
            pytest.param("gh pr list --json number", id="pr-list"),
            pytest.param("gh issue view 3", id="issue-view"),
            pytest.param("gh issue list --search delete", id="issue-list-searching-a-verb"),
            pytest.param("gh issue list --label create", id="issue-list-label-named-like-a-verb"),
            pytest.param("gh auth status", id="auth-status"),
            pytest.param("gh pr checkout 12", id="pr-checkout"),
            pytest.param("gh co 12", id="checkout-alias"),
            pytest.param("gh release download v1", id="release-download"),
            pytest.param("gh repo autolink list", id="third-level-read"),
            pytest.param("gh api repos/o/r --paginate", id="api-get-paginate"),
            pytest.param("gh api repos/o/r/pulls?state=open --jq '.[].number'", id="api-get-query-string"),
            pytest.param("gh api -H 'Accept: application/vnd.github+json' repos/o/r -i", id="api-get-header"),
            pytest.param("gh api graphql -f query='query { viewer { login } }'", id="graphql-query"),
            pytest.param("gh api graphql -f query='{ viewer { login } }'", id="graphql-shorthand-query"),
            pytest.param(
                "gh api graphql -f 'query=query { search(query: \"subscription\") { count } }'", id="graphql-string"
            ),
            pytest.param("gh api graphql -f 'query=query mutation { subscription }'", id="graphql-name"),
            pytest.param("gh api graphql -f 'query=query { force: viewer { login } }'", id="graphql-force-alias"),
            pytest.param(
                "gh api graphql -f 'query=query Q($force: Boolean) { f(flag: $force) }'", id="graphql-force-variable"
            ),
            pytest.param("gh api graphql -f 'query=# mutation\nquery { viewer { login } }'", id="graphql-comment"),
            pytest.param(
                """Gh api graphql -f 'query={ search(query:"""
                + '"""mutation { force: true }"""'
                + """) { count } }'""",
                id="graphql-block-string",
            ),
            pytest.param("gh api graphql -f 'query=query Q($n: Int!) { f(n: $n) }'", id="graphql-literal-variable"),
            pytest.param(
                "gh api graphql -f query='query Q($n: Int!) { f(n: $n) }' -F n=\"$NUM\" && gh pr view 1",
                id="graphql-separate-query-field-in-chain",
            ),
            pytest.param(
                "gh api graphql -iFquery='query Q($n: Int!) { f(n: $n) }' -F n=\"$NUM\" | cat",
                id="graphql-attached-query-field-in-pipeline",
            ),
            pytest.param(
                "gh --raw-field=query='query Q($n: Int!) { f(n: $n) }' api graphql -F n=\"$NUM\"; :",
                id="graphql-inline-long-field-before-api",
            ),
            pytest.param(
                "bash -c \"gh api graphql --field 'query=query Q(\\$n: Int!) { f(n: \\$n) }' -F n=1\"",
                id="graphql-separate-long-field-in-nested-shell",
            ),
            pytest.param(
                "gh api graphql -f query='query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){id}}'"
                " -f owner=o -F repo=r",
                id="graphql-query-with-graphql-variables",
            ),
            pytest.param("gh api graphql --paginate -f query='query { a }'", id="graphql-paginate"),
            pytest.param(
                'PR_ASSOCIATIONS=$(gh api --method GET --paginate --slurp "repos/{owner}/{repo}/commits/$CANDIDATE_SHA'
                '/pulls" -f per_page=100)',
                id="oss-release-credit-lookup",
            ),
            pytest.param(
                'gh api "search/code" --method GET --field "q=$export language:python" --jq \'.items[:5] | '
                ".[].repository.full_name' 2>/dev/null",
                id="oss-review-downstream-search",
            ),
            pytest.param(
                "UPDATED_AT=$(gh api graphql \\\n"
                "    -f query='query($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo)"
                "{discussion(number:$number){updatedAt}}}' \\\n"
                "    -f owner='{owner}' -f repo='{repo}' -F number=$CLEAN_ARGS \\\n"
                "    --jq '.data.repository.discussion.updatedAt' 2>/dev/null)",
                id="oss-analyse-discussion-updated-at",
            ),
            pytest.param("gh api -XGET search/issues -f q=x", id="get-attached"),
            pytest.param(
                'gh api -H "Authorization: Bearer $TOKEN" repos/o/r', id="run-time-value-under-a-visible-name"
            ),
            pytest.param("gh --paginate=true api repos/o/r/pulls", id="read-flag-before-api-word"),
            pytest.param("gh -X GET api repos/o/r/pulls", id="get-before-api-word"),
            pytest.param("gh api repos/o/r --jq .name > out.json 2>&1", id="redirections-are-not-endpoints"),
            pytest.param("gh pr view 1 2> err.log", id="redirection-target-is-not-an-argument"),
            pytest.param("gh api --method=get search/issues -F q=x", id="get-joined-lower-case"),
            pytest.param('gh pr view "$N"', id="variable-after-read-verb"),
            pytest.param('gh repo view "$R" --json name', id="variable-after-third-level-read"),
            pytest.param('gh issue list --label "$L"', id="variable-as-flag-value"),
            pytest.param("gh pr view $(git rev-parse HEAD)", id="substitution-after-read-verb"),
            pytest.param("gh pr diff `cat n`", id="backticks-after-read-verb"),
            pytest.param("gh api $'repos/o/r/issues' --paginate", id="ansi-c-endpoint-read"),
            pytest.param("gh pr list --search $'a\\tb'", id="ansi-c-named-escape-read"),
            pytest.param('gh codespace ports -c "$CS"', id="codespace-flag-value-is-no-verb"),
            pytest.param("python3 -c 'print(1)' 'x$'", id="dollar-before-a-closing-quote-without-gh"),
            pytest.param('_OLD_PREFIX="${_OLD_DIRNAME%"$_OLD_MODULE_DIR"}"', id="codemap-rename-nested-quotes"),
            pytest.param('_esc="${_esc//\\"/\\\\\\"}"', id="foundry-quality-stack-escaped-quotes"),
            pytest.param('echo "pid $$ ${HOME}"', id="pid-in-double-quotes"),
            pytest.param("cat <<EOF\n$$(gh pr create)\nEOF", id="pid-then-text-in-heredoc"),
            pytest.param("cat <<'EO\\\nF'\nx\nEOF\nEO\\\nF", id="continuation-in-a-quoted-delimiter-is-literal"),
            pytest.param("echo 'a$\\\nb'; gh pr view", id="continuation-in-single-quotes-is-literal"),
            pytest.param("echo a\\\\\ngh pr view", id="escaped-backslash-is-no-continuation"),
            pytest.param("echo 1 | xargs gh pr view", id="xargs-appends-to-a-read"),
            pytest.param(
                "gh pr list --json number | jq -r '.[].number' | xargs -n1 gh pr view", id="xargs-read-pipeline"
            ),
            pytest.param("printf -v x '%s' \"$y\"", id="printf-v-plain-name"),
            pytest.param("trap 'rm -f \"$tmpenv\"' EXIT INT TERM", id="oss-resolve-trap"),
            pytest.param("source .venv/bin/activate && gh pr view 1", id="source-a-file"),
            pytest.param("f() { gh pr view 1; }; f", id="function-definition"),
            pytest.param("a=(e: f); gh pr view 1", id="array-assignment"),
            pytest.param("[[ ab =~ ^(e:|b)$ ]] && gh pr view 1", id="regex-group-inside-a-word"),
            pytest.param(
                "jq -e . f.json && python3 - <<'PY'\nprint(isinstance(name, str))\nPY\ngh pr view 1",
                id="dot-as-jq-data-leaves-heredoc-alone",
            ),
            pytest.param(
                "gh api --method GET repos/:owner/:repo/pulls --paginate --field state=all", id="foundry-rule"
            ),
            pytest.param(
                'gh api --method GET "search/code" --field "q=from mypackage import language:python" --jq .items',
                id="oss-analyse-ecosystem-search",
            ),
            pytest.param("gh extension install o/gh-x", id="unknown-group"),
            pytest.param("gh mycustom create", id="user-alias-or-extension"),
            pytest.param("echo 'gh pr create'", id="quoted-text"),
            pytest.param("git log --author gh", id="gh-as-an-argument-word"),
            pytest.param("ls", id="no-gh"),
        ],
    )
    def test_passes_read(self, run_hook, command: str) -> None:
        """Static allows keep pre-approving these; the guard adds no prompt and no block.

        Scenario: reads and commands real skills run (release lookups, searches, GraphQL queries, trap and function
        definitions), so an over-eager guard shows up here as a regression in everyday work.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {}}, id="other-tool"),
            pytest.param(_bash(None), id="no-command"),
            pytest.param(_bash(["gh", "pr", "create"]), id="non-string-command"),
        ],
    )
    def test_passes_payload_without_bash_command(self, run_hook, payload: dict) -> None:
        """Nothing to inspect is never a block.

        Scenario: a non-Bash tool call, a Bash call with no command and one whose command is a list reach the guard;
        none carries text to judge, so each passes.
        """
        result = run_hook("gh-write-guard.js", payload)

        assert result.returncode == 0, result.stderr

    def test_passes_malformed_stdin(self) -> None:
        """A payload that is not JSON leaves the call to normal permission handling."""
        result = _run_node(GUARD, "not json")

        assert result.returncode == 0, result.stderr


@_skip_node_unavailable
class TestMissingLibrary:
    """Without ``lib/shell-git.js`` the guard asks for every Bash command."""

    @pytest.fixture
    def bare_hook(self, tmp_path: Path) -> Path:
        """Copy the guard to a directory with no ``lib/`` beside it, as a broken install would leave it."""
        hook = tmp_path / "bare-hooks" / "gh-write-guard.js"
        hook.parent.mkdir()
        hook.write_bytes(GUARD.read_bytes())
        return hook

    @pytest.mark.parametrize(
        ("command", "asks"),
        [
            pytest.param("gh pr create -t x", True, id="write-asks"),
            pytest.param("gh api repos/o/r", True, id="any-api-asks"),
            pytest.param("gh pr view 1", True, id="read-asks"),
            pytest.param("ls", True, id="no-gh-asks"),
        ],
    )
    def test_fails_closed(self, bare_hook: Path, command: str, asks: bool) -> None:
        """A missing lexer requests permission rather than allowing silently or blocking unconditionally.

        Scenario: the guard script runs with no ``lib/`` beside it; a command naming gh with ``api`` or a write verb
        asks naming the missing lexer, as do commands that do not name gh.
        """
        result = _run_node(bare_hook, json.dumps(_bash(command)))

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
        assert decision.get("permissionDecision") == ("ask" if asks else None)
        assert ("shell-git.js" in decision.get("permissionDecisionReason", "")) is asks
        assert result.stderr == ""


APPROVED = "gh pr create --title fix --body-file body.md"
#: A GraphQL ref update whose ``force`` sits in a nested variable object (``input.force``), not in the query text.
GRAPHQL_NESTED_FORCE = (
    "gh api graphql -f query='mutation($i:UpdateRefInput!){updateRef(input:$i){ref{name}}}' "
    "-F 'i[refId]=R' -F 'i[oid]=abc' -F 'i[force]=true'"
)
#: The batch form: ``force`` inside an element of a list variable (``refUpdates[].force``).
GRAPHQL_LIST_FORCE = (
    'gh api graphql -f query=\'mutation($u:[RefUpdate!]!){updateRefs(input:{repositoryId:"R",refUpdates:$u})'
    "{clientMutationId}}' -F 'u[][name]=refs/heads/main' -F 'u[][force]=true'"
)
#: What the guard prints when this call spent the user's approval.
SPENT_ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "one-time gh-write approval spent",
    }
}
RUN_ACTION = "gh workflow run dispatch_gpu-tests.yml --repo o/r -f ref=abc123 -f gpu=A100"
#: What the guard prints when this call spent the user's ``gh-run`` approval.
SPENT_RUN_ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "one-time gh-run approval spent",
    }
}
#: What the guard prints when this call spent the user's ``gh-api`` approval.
SPENT_API_ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "one-time gh-api approval spent",
    }
}


def _spent_allow(scope_id: str) -> dict:
    """Return what the guard prints when it spends a token of ``scope_id``, the scope the shared classifier assigns."""
    return {"gh-api-once": SPENT_API_ALLOW, "gh-run-once": SPENT_RUN_ALLOW}.get(scope_id, SPENT_ALLOW)


_skip_node_or_git_unavailable = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("git") is None, reason="requires node and git to resolve a checkout"
)


@pytest.fixture(scope="module", name="checkout_template")
def _checkout_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build one git checkout with a single commit; cases copy it.

    No ``GIT_*`` variable steers git. Dropping them also drops the suite-wide maintenance guard, so each call turns
    background maintenance off itself: its lock file vanishes from ``.git/objects`` while a case copies the template.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    template = tmp_path_factory.mktemp("template") / "repo"
    template.mkdir()
    for args in (
        ["init", "-b", "main"],
        ["-c", "user.name=T", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "i"],
    ):
        command = ["git", "-c", "maintenance.auto=false", *args]
        subprocess.run(command, cwd=template, check=True, capture_output=True, timeout=HANG_LIMIT, env=env)
    return template


@pytest.fixture(name="new_checkout")
def _new_checkout(checkout_template: Path) -> Callable[[Path], Path]:
    """Return a callable creating a git checkout with one commit at a path, as a copy of the module template."""

    def _copy(path: Path) -> Path:
        """Copy the template checkout to ``path`` and return it."""
        return shutil.copytree(checkout_template, path)

    return _copy


@pytest.fixture(name="checkout")
def _checkout(tmp_path: Path, new_checkout: Callable[[Path], Path]) -> Path:
    """Session project checkout holding the token."""
    return new_checkout(tmp_path / "repo")


def _call(command: str, checkout: Path, call_id: str | None = "toolu_call", **extra: object) -> dict:
    """Build the ``PreToolUse(Bash)`` payload of one tool call in ``checkout``; ``call_id`` None leaves it out.

    The calling session is the one the token fixtures record approvals for, unless ``extra`` names another.
    """
    payload = {**_bash(command), "cwd": str(checkout), "session_id": "sess-grant", **extra}
    return payload if call_id is None else {**payload, "tool_use_id": call_id}


@pytest.fixture(name="guard")
def _guard(run_hook, checkout: Path, approval_transcript):
    """Return a callable running the guard on one payload with ``CLAUDE_PROJECT_DIR`` bound to ``project``.

    The payload carries the checkout's session transcript, as the harness sends ``transcript_path`` with every call,
    unless the case sets its own.
    """

    def _run(payload: dict, project: Path | None = None) -> subprocess.CompletedProcess:
        """Run gh-write-guard as the harness does in session project ``project`` (default: the checkout)."""
        env = {"CLAUDE_PROJECT_DIR": str(project or checkout), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"}
        sent = {"transcript_path": str(approval_transcript(checkout)), **payload}
        return run_hook("gh-write-guard.js", sent, cwd=checkout, env_extra=env)

    return _run


@_skip_node_or_git_unavailable
class TestOneTimeApproval:
    """The user's ``gh-write`` approval lets exactly that command run once; everything else stays blocked."""

    @pytest.mark.parametrize(
        "command",
        [pytest.param(APPROVED, id="exact"), pytest.param(f"  {APPROVED}\n", id="surrounding-whitespace")],
    )
    def test_approved_command_spends_the_token(self, guard, gh_write_token, checkout: Path, command: str) -> None:
        """The whole command, trimmed, equals the token's: the guard prints ``allow`` and the token is spent.

        Scenario: the user approved one exact command; running that text (with or without surrounding whitespace)
        passes once and consumes the token, so the approval cannot be replayed.
        """
        token = gh_write_token(checkout, APPROVED)
        result = guard(_call(command, checkout))
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW)
        assert not token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api repos/o/r/issues -X POST", id="explicit-post"),
            pytest.param("gh api repos/o/r/issues -f title=x", id="fields-imply-post"),
            pytest.param("gh api repos/o/r --input body.json", id="input-body"),
            pytest.param("gh api graphql -f 'query=mutation { addStar { x } }'", id="graphql-mutation"),
        ],
    )
    def test_display_flag_write_still_spends_exact_approval(
        self, guard, gh_api_token, checkout: Path, command: str
    ) -> None:
        """The display flag leaves ordinary API writes subject to the same single-use ``gh-api`` approval."""
        command = f"{command} --allow-escape-sequences"
        token = gh_api_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_API_ALLOW)
        assert not token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(f"{APPROVED} --draft", id="extra-argument"),
            pytest.param(APPROVED.replace(" ", "  ", 1), id="inner-whitespace"),
            pytest.param(f"{APPROVED}; gh pr merge 1", id="second-command"),
            pytest.param("gh issue close 3", id="other-write"),
            pytest.param(f"bash -c '{APPROVED}'", id="wrapped"),
        ],
    )
    def test_other_text_is_blocked_and_keeps_the_token(
        self, guard, gh_write_token, checkout: Path, command: str
    ) -> None:
        """Any other text is a write the user did not see: blocked, and the approved command can still run.

        Scenario: a token exists for ``APPROVED``; an extra argument, changed whitespace, a chained second write, a
        different write or a wrapper around it is blocked naming the mismatch and leaves the token untouched.
        """
        token = gh_write_token(checkout, APPROVED)
        result = guard(_call(command, checkout))
        assert (result.returncode, "approves another command" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            pytest.param({"expires_at": "2026-01-01T00:00:00.000Z"}, "has expired", id="expired"),
            pytest.param({"version": 2}, "unknown record version", id="unknown-version"),
            pytest.param({"scope": "push-once"}, "unknown scope", id="other-scope"),
            pytest.param({"answer": "Decline"}, "does not hold answer Approve", id="other-answer"),
            pytest.param({"command": None}, "lacks command", id="no-command"),
            pytest.param({"command": ""}, "no command text", id="empty-command"),
        ],
    )
    def test_invalid_token_is_no_approval(
        self, guard, gh_write_token, checkout: Path, overrides: dict, reason: str
    ) -> None:
        """An expired, unknown or malformed token allows nothing; it is left in place and the reason is named.

        Scenario: the token for ``APPROVED`` is written with one invalid field (expiry, version, scope, answer or
        command); the exact approved text is still blocked, with the defect in stderr.
        """
        token = gh_write_token(checkout, APPROVED, **overrides)
        result = guard(_call(APPROVED, checkout))
        assert (result.returncode, reason in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        ("extra", "call_id", "reason"),
        [
            pytest.param({"agent_id": "agent-7"}, "toolu_call", "spawned agent", id="spawned-agent"),
            pytest.param({}, None, "tool_use_id", id="no-call-id"),
            pytest.param(
                {"session_id": "another-session"}, "toolu_call", "not given in this session", id="other-session"
            ),
            pytest.param({"session_id": None}, "toolu_call", "no session_id", id="no-session-id"),
        ],
    )
    def test_call_that_cannot_spend_keeps_the_token(
        self, guard, gh_write_token, checkout: Path, extra: dict, call_id: str | None, reason: str
    ) -> None:
        """A call of a spawned agent or another session, or one without a call or session ID, is blocked.

        Scenario: a valid token and the exact approved text, but the call comes from a subagent or another session, or
        carries no call or session ID; only the approving session's identified call may spend the approval, so the
        token stays.
        """
        token = gh_write_token(checkout, APPROVED)
        result = guard(_call(APPROVED, checkout, call_id, **extra))
        assert (result.returncode, reason in result.stderr) == (2, True)
        assert token.exists()

    def test_another_projects_token_is_no_approval(
        self, guard, gh_write_token, checkout: Path, tmp_path: Path, new_checkout: Callable[[Path], Path]
    ) -> None:
        """A token in a checkout other than the session project allows nothing there.

        Scenario: the approval lives in one checkout while the session project is another; the guard looks only in the
        session project's git common dir, so the write stays blocked and the token is kept.
        """
        token = gh_write_token(checkout, APPROVED)
        result = guard(_call(APPROVED, checkout), project=new_checkout(tmp_path / "project"))
        assert (result.returncode, "session project" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize("process_count", [2, 4])
    def test_spent_token_allows_only_its_own_call(
        self, guard, gh_write_token, approval_transcript, checkout: Path, tmp_path: Path, process_count: int
    ) -> None:
        """Concurrent Foundry roots spend one token for their shared call; another call with that text is blocked.

        Scenario: 2 or 4 loaded copies of the guard see the same approved call at once; every copy prints ``allow``,
        exactly one spent claim remains, a repeat of the same call id still passes and a new call id is blocked.
        """
        token = gh_write_token(checkout, APPROVED)
        hooks = _copy_guard(tmp_path, process_count)
        payload = json.dumps(_call(APPROVED, checkout, "toolu_one", transcript_path=str(approval_transcript(checkout))))
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update({"CLAUDE_PROJECT_DIR": str(checkout), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"})
        results = _run_concurrently(hooks, payload, checkout, env)
        assert [(code, json.loads(out)) for code, out in results] == [(0, SPENT_ALLOW)] * process_count
        assert not token.exists()
        assert len(list(token.parent.glob(f"{token.name}.spent-*"))) == 1
        same_call = guard(_call(APPROVED, checkout, "toolu_one"))
        next_call = guard(_call(APPROVED, checkout, "toolu_two"))
        assert [same_call.returncode, next_call.returncode] == [0, 2]

    def test_command_without_an_exact_argv_is_never_approved(self, guard, gh_write_token, checkout: Path) -> None:
        """Quoting the shells read differently fails closed even when a token holds exactly that text.

        Scenario: a locale-string title leaves no exact argv; approving its literal text cannot make the call
        readable, so it stays blocked and the token is kept.
        """
        command = 'gh pr create --title $"fix"'
        token = gh_write_token(checkout, command)
        result = guard(_call(command, checkout))
        assert result.returncode == 2, result.stderr
        assert result.stdout == ""
        assert result.stderr.startswith("gh write blocked — gh pr create.")
        assert "No gh-write approval covers this call" in result.stderr
        assert token.exists()

    def test_block_names_the_question_to_ask(self, guard, checkout: Path) -> None:
        """With no token the block tells Claude the exact question shape, and what to do outside a repository.

        Scenario: a write with no approval on disk is blocked, and the message carries the whole recipe the model needs
        to get one: the tool, header, option labels, command span rule and the no-git fallback.
        """
        needles = ("AskUserQuestion", "`gh-write`", "`Approve` / `Decline`", "inline code span", "Outside a git")
        result = guard(_call(APPROVED, checkout))
        assert result.returncode == 2
        assert [needle for needle in needles if needle not in result.stderr] == []

    def test_outside_a_repository_stays_blocked(self, run_hook, tmp_path: Path) -> None:
        """Without a git checkout there is no token location: the write is blocked and the user runs it.

        Scenario: the session project is a plain directory, so no approval can be stored; the block says it is not a
        git work tree and the user must run the command themselves.
        """
        plain = tmp_path / "plain"
        plain.mkdir()
        env = {"CLAUDE_PROJECT_DIR": str(plain), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"}
        result = run_hook("gh-write-guard.js", _call(APPROVED, plain), cwd=plain, env_extra=env)
        assert (result.returncode, "not a git work tree" in result.stderr) == (2, True)


@_skip_node_or_git_unavailable
class TestRunActionApproval:
    """The user's ``gh-run`` approval lets one CI run action run once; the ``gh-write`` token never covers it."""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(RUN_ACTION, id="workflow-run"),
            pytest.param("gh run rerun 77 --failed", id="run-rerun"),
            pytest.param("gh run cancel 77", id="run-cancel"),
            pytest.param("gh -R o/r workflow run ci.yml", id="repo-flag-before-the-verb"),
        ],
    )
    def test_approved_run_action_spends_the_run_token(self, guard, gh_run_token, checkout: Path, command: str) -> None:
        """The exact approved run action passes once and consumes the ``gh-run`` token.

        Scenario: the user answered ``gh-run`` for one dispatch, rerun or cancel; running that text allows it with the
        run reason and the token cannot be replayed.
        """
        token = gh_run_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_RUN_ALLOW)
        assert not token.exists()

    def test_write_token_does_not_cover_a_run_action(self, guard, gh_write_token, checkout: Path) -> None:
        """A ``gh-write`` token for the exact run action allows nothing: the guard asks for ``gh-run``.

        Scenario: a token of the wrong scope exists for ``RUN_ACTION``; the call is blocked naming the run gate and
        the token stays unspent.
        """
        token = gh_write_token(checkout, RUN_ACTION)
        result = guard(_call(RUN_ACTION, checkout))

        assert (result.returncode, "No gh-run approval covers this call" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(APPROVED, id="pr-create"),
            pytest.param("gh run delete 77", id="run-delete"),
            pytest.param("gh workflow disable ci.yml", id="workflow-disable"),
            pytest.param("gh workflow enable ci.yml", id="workflow-enable"),
        ],
    )
    def test_run_token_does_not_cover_other_writes(self, guard, gh_run_token, checkout: Path, command: str) -> None:
        """A ``gh-run`` token for the exact text of any other gh write allows nothing: that write needs ``gh-write``.

        Scenario: the run token names a command the guard gates under ``gh-write``; the call is blocked naming that
        gate and the run token stays unspent.
        """
        token = gh_run_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, "No gh-write approval covers this call" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(f"{RUN_ACTION} -f extra=1", id="extra-input"),
            pytest.param(f"{RUN_ACTION}; gh run cancel 1", id="second-command"),
            pytest.param("gh workflow run other.yml", id="other-workflow"),
        ],
    )
    def test_other_text_is_blocked_and_keeps_the_run_token(
        self, guard, gh_run_token, checkout: Path, command: str
    ) -> None:
        """Any text but the approved run action is blocked and the approval stays usable for the approved text."""
        token = gh_run_token(checkout, RUN_ACTION)
        result = guard(_call(command, checkout))

        assert (result.returncode, "approves another command" in result.stderr) == (2, True)
        assert token.exists()

    def test_spawned_agent_never_spends_a_run_token(self, guard, gh_run_token, checkout: Path) -> None:
        """A subagent's call is blocked even with the exact approved run action on disk."""
        token = gh_run_token(checkout, RUN_ACTION)
        result = guard(_call(RUN_ACTION, checkout, agent_id="agent-7"))

        assert (result.returncode, "spawned agent never spends the user's gh-run approval" in result.stderr) == (
            2,
            True,
        )
        assert token.exists()


API_WRITES = [
    pytest.param("gh api repos/o/r/issues -f title=x", id="fields-imply-post"),
    pytest.param("gh api -X POST repos/o/r/actions/workflows/ci.yml/dispatches -f ref=main", id="dispatch-route"),
    pytest.param("gh api -X POST repos/o/r/actions/runs/7/rerun", id="rerun-route"),
    pytest.param("gh api graphql -f 'query=mutation { addStar { x } }'", id="graphql-mutation"),
    pytest.param("gh -R o/r api repos/o/r/issues -X POST", id="repo-flag-before-api"),
    pytest.param("GH API repos/o/r/issues -X POST", id="case-ignored"),
]

#: The api writes a token can be recorded for: a program word spelled `GH` is never recorded, for any gh scope.
API_WRITES_WITH_TOKEN = [case for case in API_WRITES if case.id != "case-ignored"]


@_skip_node_or_git_unavailable
class TestApiWriteApproval:
    """The user's ``gh-api`` approval lets one ``gh api`` write run once; no other gh token covers it."""

    @pytest.mark.parametrize("command", API_WRITES)
    def test_api_write_is_blocked_naming_the_api_gate(self, run_hook, command: str) -> None:
        """A ``gh api`` write is a hard deny whose block names the ``gh-api`` question and its record file.

        Scenario: the write needs the user's approval of that exact command; the message tells the model to ask
        ``gh-api`` and to show the endpoint, method and every field.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert result.stderr.startswith("gh api write blocked — ")
        assert "No gh-api approval covers this call" in result.stderr
        assert "header `gh-api`" in result.stderr
        assert "claude-gh-api-approval.json" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api repos/o/r/issues", id="plain-get"),
            pytest.param("gh api -X GET repos/o/r/issues -f state=open", id="explicit-get-fields"),
            pytest.param("gh api graphql -f 'query=query { viewer { login } }'", id="graphql-query"),
            pytest.param(
                "gh api -X GET repos/acme/graphql-tools/issues -f query=plain", id="explicit-get-query-field-rest-path"
            ),
            pytest.param("gh api -X GET repos/o/r/contents/a%20b.md -f query=x", id="explicit-get-query-field-encoded"),
        ],
    )
    def test_api_read_stays_free(self, run_hook, command: str) -> None:
        """A ``gh api`` call that only reads passes with no question, as at ``HEAD``."""
        result = run_hook("gh-write-guard.js", _bash(command))

        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

    @pytest.mark.parametrize(
        ("command", "free"),
        [
            pytest.param("gh run watch 123 --repo o/r", True, id="literal-run-id"),
            pytest.param("gh run watch $r --repo o/r", True, id="variable-run-id"),
            pytest.param(
                "for r in 1 2; do gh run watch $r --repo o/r --interval 30 >/dev/null 2>&1; done", True, id="loop"
            ),
            pytest.param("env gh run watch $r --repo o/r", True, id="behind-env"),
            pytest.param("doas gh run watch $r --repo o/r", True, id="behind-modeled-wrapper"),
            pytest.param("foo gh run watch $r --repo o/r", False, id="behind-unmodeled-program"),
            pytest.param("gh run view watch $r", False, id="watch-is-an-operand"),
        ],
    )
    def test_gh_run_watch_operands_are_data(self, run_hook, command: str, free: bool) -> None:
        """``watch`` that gh itself takes as its ``run`` subcommand never reads its operands as shell source.

        A run-id variable after ``gh run watch`` is an ordinary operand, so a polling loop passes with no question. The
        same word as a wrapper (``watch CMD``), behind a program the guard does not model as a wrapper, or as a later
        operand keeps the runner reading, and an operand it cannot read still asks.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        if free:
            assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
        else:
            # An explicit ask on a clean exit, never a crash that leaves the command unjudged.
            assert result.returncode == 0
            assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
            assert result.stderr == ""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api repos/graphql/graphql-js/issues/1/comments -f body=hi", id="repo-named-graphql"),
            pytest.param("gh api repos/o/graphql/dispatches -f event_type=deploy", id="dispatch-to-repo-named-graphql"),
            pytest.param("gh api repos/o/r/issue%73 -f title=x", id="percent-escape-in-path"),
            pytest.param("gh api repos/o/r/contents/a%20b.md -F message=m", id="percent-space-in-path"),
            pytest.param("gh api repos/o/my-graphql-app/labels -f name=bug", id="graphql-inside-a-name"),
            pytest.param("gh api /graphql -f 'query=query { viewer { login } }'", id="leading-slash-graphql-query"),
            pytest.param("gh api -X PUT repos/o/graphql/contents/a.md --input body.json", id="input-to-rest-path"),
        ],
    )
    def test_rest_write_to_a_path_naming_graphql_keeps_its_api_stop(self, run_hook, command: str) -> None:
        """A REST write whose path holds ``graphql`` or a percent escape still asks ``gh-api``, as at ``HEAD``.

        Scenario: the over-inclusive GraphQL endpoint match must add the force and placeholder stops, never replace
        the REST rule that fields without an explicit GET make a POST, or the write would run with no question.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert result.returncode == 2, f"{command!r} was not blocked"
        assert result.stderr.startswith("gh api write blocked — ")

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api '{repo}' -F 'query=query { :owner }'", id="bare-segment"),
            pytest.param("gh api 'https://api.github.com/{repo}' -F 'query=query { :owner }'", id="full-url-brace"),
            pytest.param("gh api 'https://api.github.com/:repo' -F 'query=query { :owner }'", id="full-url-colon"),
            pytest.param("gh api 'https://api.github.com/{repo}/' -F 'query=query { :owner }'", id="full-url-slash"),
            pytest.param("gh api './graphql' -F 'query=query { :owner }'", id="dot-segment"),
            pytest.param("gh api 'x/../graphql' -F 'query=query { :owner }'", id="parent-segment"),
            pytest.param("gh api 'https://api.github.com/./graphql' -F 'query=query { :owner }'", id="full-url-dot"),
            pytest.param("gh api '/../graphql' -F 'query=query { :owner }'", id="parent-above-root"),
        ],
    )
    def test_endpoint_placeholder_that_may_expand_to_graphql_is_banned(self, run_hook, command: str) -> None:
        """A lone endpoint placeholder gh may expand to ``graphql`` gets the typed-placeholder ban, no approval path."""
        result = run_hook("gh-write-guard.js", _bash(command))

        assert (result.returncode, "gh force update blocked" in result.stderr) == (2, True)

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api graphql -F 'query={branch}{__typename}'", id="bare-branch"),
            pytest.param("gh api graphql -F 'query=query { :owner }'", id="colon-owner"),
            pytest.param(
                'gh api graphql -F \'query=query { repository(owner: "{owner}", name: "{repo}") { id } }\'',
                id="placeholders-in-strings",
            ),
            pytest.param(
                "gh api graphql -F 'query=mutation { addStar(input: {starrableId: \"{repo}\"}) { clientMutationId } }'",
                id="mutation-placeholder-in-string",
            ),
            pytest.param(
                "gh api graphql -F 'query=mutation { addStar(input: {starrableId: \"x\"}) { clientMutationId } } # {branch}'",
                id="mutation-placeholder-in-comment",
            ),
        ],
    )
    def test_typed_placeholder_query_is_banned_with_no_approval(self, run_hook, command: str) -> None:
        """A ``-F`` query holding a gh placeholder is a banned force-style stop that names the typed variable.

        Scenario: gh expands the placeholder before it sends, and a branch name may hold quotes or braces, so the
        force check cannot judge the sent document; no approval path exists, and a typed variable is the way out.
        """
        result = run_hook("gh-write-guard.js", _bash(command))

        assert (result.returncode, "gh force update blocked" in result.stderr) == (2, True)
        assert "typed variable" in result.stderr

    @pytest.mark.parametrize(
        "endpoint",
        [
            pytest.param("/graphql", id="leading-slash"),
            pytest.param("graphql/", id="trailing-slash"),
            pytest.param("GraphQL", id="mixed-case"),
            pytest.param("api/graphql", id="api-prefix"),
            pytest.param("https://api.github.com/graphql", id="full-url"),
            pytest.param("%67raphql", id="encoded-letter"),
        ],
    )
    def test_graphql_endpoint_spelling_gets_the_same_force_and_placeholder_stops(self, run_hook, endpoint: str) -> None:
        """A GraphQL endpoint spelled other than the bare word ``graphql`` is still banned for a force or placeholder.

        Scenario: gh sends a plain ``query`` field of such a spelling as a GraphQL document too, so the typed
        placeholder query and the force argument must stop with no approval path whatever the spelling.
        """
        placeholder = f"gh api {endpoint} -F 'query=query {{ repository(owner: \"{{owner}}\") {{ id }} }}'"
        force = f"gh api {endpoint} -f 'query=mutation {{ m(input: {{force: true}}) {{ id }} }}'"
        for command in (placeholder, force):
            result = run_hook("gh-write-guard.js", _bash(command))
            assert (result.returncode, "gh force update blocked" in result.stderr) == (2, True), command

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh api graphql -F 'query=mutation { m(input: {{branch}: true}) { id } }'", id="braces-name"),
            pytest.param(
                "gh api graphql -F 'query=mutation { m(input: {x: 1, :branch: true}) { id } }'", id="colon-name"
            ),
        ],
    )
    def test_placeholder_in_a_force_argument_name_is_banned(self, run_hook, command: str) -> None:
        """A placeholder standing where an argument name goes may expand to ``force``, so it gets no approval."""
        result = run_hook("gh-write-guard.js", _bash(command))

        assert (result.returncode, "gh force update blocked" in result.stderr) == (2, True)

    @pytest.mark.parametrize("command", API_WRITES_WITH_TOKEN)
    def test_approved_api_write_spends_the_api_token(self, guard, gh_api_token, checkout: Path, command: str) -> None:
        """The exact approved api write passes once and consumes the ``gh-api`` token."""
        token = gh_api_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_API_ALLOW)
        assert not token.exists()

    @pytest.mark.parametrize("command", API_WRITES_WITH_TOKEN)
    def test_write_token_does_not_cover_an_api_write(self, guard, gh_write_token, checkout: Path, command: str) -> None:
        """A ``gh-write`` token for the exact api write allows nothing: the guard asks for ``gh-api``."""
        token = gh_write_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, "No gh-api approval covers this call" in result.stderr) == (2, True)
        assert token.exists()

    def test_run_token_does_not_cover_an_api_write(self, guard, gh_run_token, checkout: Path) -> None:
        """A ``gh-run`` token for the exact api dispatch route allows nothing: the guard asks for ``gh-api``."""
        command = "gh api -X POST repos/o/r/actions/workflows/ci.yml/dispatches -f ref=main"
        token = gh_run_token(checkout, command)
        result = guard(_call(command, checkout))

        assert (result.returncode, "No gh-api approval covers this call" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        ("command", "gate"),
        [
            pytest.param(APPROVED, "gh-write", id="pr-create"),
            pytest.param("gh run delete 77", "gh-write", id="run-delete"),
            pytest.param(RUN_ACTION, "gh-run", id="run-action"),
        ],
    )
    def test_api_token_does_not_cover_other_commands(
        self, guard, gh_api_token, checkout: Path, command: str, gate: str
    ) -> None:
        """A ``gh-api`` token for the exact text of any other gh write allows nothing: that write has its own gate."""
        token = gh_api_token(checkout, command)
        result = guard(_call(command, checkout))

        assert result.returncode == 2
        assert (f"No {gate} approval covers this call" in result.stderr, "No gh-api approval" in result.stderr) == (
            True,
            False,
        )
        assert token.exists()

    def test_ambiguous_word_before_api_keeps_the_gh_write_gate(self, run_hook) -> None:
        """An unknown flag before ``api`` leaves its scope with ``gh-write``, as at ``HEAD``.

        Scenario: ``gh --silent api …`` reads ``api`` as the command word or as the flag's value, so the guard does not
        claim it for the api gate and asks ``gh-write``, the question the writer would also record it under.
        """
        result = run_hook("gh-write-guard.js", _bash("gh --silent api repos/o/r/issues -X POST"))

        assert result.returncode == 2
        assert "No gh-write approval covers this call" in result.stderr

    def test_spawned_agent_never_spends_an_api_token(self, guard, gh_api_token, checkout: Path) -> None:
        """A subagent's call is blocked even with the exact approved api write on disk."""
        command = "gh api repos/o/r/issues -f title=x"
        token = gh_api_token(checkout, command)
        result = guard(_call(command, checkout, agent_id="agent-7"))

        assert (result.returncode, "spawned agent never spends the user's gh-api approval" in result.stderr) == (
            2,
            True,
        )
        assert token.exists()


@_skip_node_or_git_unavailable
class TestForceUpdateNeverApproved:
    """A gh force update to remote history is blocked even with a token for its exact text (no force to a remote)."""

    @pytest.mark.parametrize("ignored", [",", "# comment\n", "\t,\r\n", "\ufeff"])
    def test_ignored_graphql_tokens_do_not_hide_force(self, guard, checkout: Path, ignored: str) -> None:
        """GraphQL ignored tokens leave the force argument intact in the hook's policy decision."""
        command = f"gh api graphql -f 'query=mutation {{ m(force{ignored}: true) {{ id }} }}'"
        result = guard(_call(command, checkout))
        assert result.returncode == 2, result.stderr
        assert "gh force update blocked" in result.stderr

    @pytest.mark.parametrize(
        "query",
        [
            pytest.param("mutation { m(input: {force: false}) { id } }", id="graphql-force-false"),
            pytest.param(
                "mutation M($force: Boolean) { force: m(force: false, flag: $force) { id } }",
                id="graphql-force-false-with-other-names",
            ),
        ],
    )
    def test_literal_false_force_can_be_approved(self, guard, gh_api_token, checkout: Path, query: str) -> None:
        """An inline GraphQL mutation with literal false uses ordinary single-use approval."""
        command = f"gh api graphql -f 'query={query}'"
        token = gh_api_token(checkout, command)
        result = guard(_call(command, checkout))
        assert result.returncode == 0, result.stderr
        assert not token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh repo sync o/fork --force", id="repo-sync-force"),
            pytest.param("gh repo sync --force=true", id="repo-sync-force-value"),
            pytest.param("gh pr update-branch 7 --rebase", id="pr-update-branch-rebase"),
            pytest.param("gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true -f sha=abc", id="api-field"),
            pytest.param(
                "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true -f sha=abc --allow-escape-sequences",
                id="api-force-with-escape-display",
            ),
            pytest.param("gh api -X PATCH repos/o/r/git/refs/heads/main -f force=1 -f sha=abc", id="api-field-one"),
            pytest.param("gh api -X PATCH repos/o/r/git/refs/heads/main --input body.json", id="api-input-ref"),
            pytest.param(
                'gh api graphql -f query=\'mutation { updateRef(input: {refId: "x", oid: "y", force: true}) { clientMutationId } }\'',
                id="graphql-force",
            ),
            pytest.param("gh api graphql -F query=@update.graphql", id="graphql-query-file"),
            pytest.param(
                "gh api graphql --field=query=\"$DOC\" -f 'name=$literal'; gh pr view 1",
                id="graphql-runtime-query-with-literal-sibling",
            ),
            pytest.param(
                "gh api graphql -f 'query=mutation { m(force # ignored\n, : true) { id } }'; :",
                id="graphql-ignored-tokens-with-approval",
            ),
            pytest.param("gh issue close 3; gh repo sync --force", id="force-after-another-write"),
            pytest.param(GRAPHQL_NESTED_FORCE, id="graphql-nested-variable-force"),
            pytest.param(GRAPHQL_LIST_FORCE, id="graphql-nested-list-force"),
            pytest.param(
                "gh api -X PATCH repos/o/r/git/refs/heads/main -f 'ref[Force]=1' -f sha=abc", id="rest-nested-force"
            ),
            pytest.param("gh api graphql --input body.json", id="graphql-input-body"),
        ],
    )
    def test_token_for_the_exact_text_does_not_allow(self, guard, gh_write_token, checkout: Path, command: str) -> None:
        """The force check runs before any token is read: blocked, no question offered, the token untouched.

        A user who approved the text still gets no force update: the ban mirrors the git force-push ban, which no
        approval lifts either.
        """
        token = gh_write_token(checkout, command)
        result = guard(_call(command, checkout))
        assert (result.returncode, "gh force update blocked" in result.stderr, token.exists()) == (2, True, True)
        assert "AskUserQuestion" not in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh repo sync o/fork", id="repo-sync"),
            pytest.param("gh pr update-branch 7", id="pr-update-branch-merge"),
            pytest.param(
                "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=false -f sha=abc", id="api-force-false"
            ),
            pytest.param("gh api -X POST repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc", id="api-create-ref"),
            pytest.param(
                GRAPHQL_NESTED_FORCE.replace("i[force]=true", "i[force]=false"), id="graphql-nested-force-false"
            ),
        ],
    )
    def test_non_force_write_stays_approvable(
        self, guard, gh_token, command_scope_id, checkout: Path, command: str
    ) -> None:
        """The same commands without force are ordinary gh writes: the user's exact-text token lets them run once.

        Scenario: the near twins of the banned force updates (plain sync, merge-style branch update, ``force=false``,
        ref creation) prove the force check bans force only and does not over-block neighbouring writes.
        """
        gh_token(checkout, command)
        result = guard(_call(command, checkout))
        assert (result.returncode, json.loads(result.stdout or "{}")) == (0, _spent_allow(command_scope_id(command)))

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(GRAPHQL_NESTED_FORCE, id="graphql-nested-variable-force"),
            pytest.param(GRAPHQL_LIST_FORCE, id="graphql-nested-list-force"),
            pytest.param("gh api graphql --input body.json", id="graphql-input-body"),
        ],
    )
    def test_nested_force_is_a_force_update_without_a_token(self, guard, checkout: Path, command: str) -> None:
        """A force nested in a variable object or list, or hidden in a GraphQL body file, is banned, not just a write.

        Before the fix the key test matched only a top-level ``force`` field, so these read as plain mutations that an
        exact-text token could allow; the ban must hold before any token is read.
        """
        result = guard(_call(command, checkout))
        assert (result.returncode, "gh force update blocked" in result.stderr) == (2, True)


@_skip_node_or_git_unavailable
class TestTranscriptProof:
    """A token is spent only when the session transcript proves the user answered ``Approve`` to its own question."""

    def test_token_without_its_question_is_no_approval(self, guard, gh_write_token, checkout: Path) -> None:
        """A token naming a question the transcript lacks — a forged record — allows nothing and is kept.

        Writing the record file is the self-grant the name guard tries to stop; the transcript proof makes a forged
        record worthless even where a spelling slips past that guard.
        """
        token = gh_write_token(checkout, APPROVED, question_id="toolu_forged000000000000000")
        result = guard(_call(APPROVED, checkout))
        assert (result.returncode, "not in the session transcript" in result.stderr) == (2, True)
        assert token.exists()

    @pytest.mark.parametrize(
        ("shape", "reason"),
        [
            pytest.param({"answer": "Decline"}, "no Approve answer", id="answered-deny"),
            pytest.param({"prefilled": True}, "pre-filled", id="prefilled-answer"),
            pytest.param({"is_error": True}, "no Approve answer", id="error-result"),
            pytest.param({"age_minutes": 20}, "older than", id="stale-answer"),
            pytest.param({"header": "git-push"}, "asks no gh-write question", id="other-header"),
            pytest.param({"question": "Close it: `gh issue close 9`?"}, "asks no gh-write question", id="other-text"),
        ],
    )
    def test_unproven_answer_is_no_approval(
        self, guard, gh_write_token, approval_answer, checkout: Path, shape: dict, reason: str
    ) -> None:
        """An approving call that is not the user's fresh ``Approve`` to this very question allows nothing.

        Each case plants a token whose ``question_id`` names a transcript call differing in one way from what the
        writer requires: the answer, who picked it, the result, its age, the header or the question text.
        """
        question = f"Open the PR: `{APPROVED}`?"
        call_id = approval_answer(
            checkout,
            shape.get("header", "gh-write"),
            shape.get("question", question),
            shape.get("answer", "Approve"),
            answered_at=datetime.now(timezone.utc) - timedelta(minutes=shape.get("age_minutes", 0)),
            prefilled=shape.get("prefilled", False),
            is_error=shape.get("is_error", False),
        )
        token = gh_write_token(checkout, APPROVED, question=question, question_id=call_id)
        result = guard(_call(APPROVED, checkout))
        assert (result.returncode, reason in result.stderr) == (2, True), result.stderr
        assert token.exists()

    def test_question_naming_another_command_is_no_approval(
        self, guard, gh_write_token, approval_answer, checkout: Path
    ) -> None:
        """The proven question must name the token's command: a record pairing a real answer with other text is refused.

        The user approved ``gh issue close 9``; a token carrying that answer's id and question but another ``command``
        must not run the other command.
        """
        question = "Close it: `gh issue close 9`?"
        call_id = approval_answer(checkout, "gh-write", question)
        token = gh_write_token(checkout, APPROVED, question=question, question_id=call_id)
        result = guard(_call(APPROVED, checkout))
        assert (result.returncode, "names another command" in result.stderr) == (2, True), result.stderr
        assert token.exists()

    @pytest.mark.parametrize(
        ("transcript", "reason"),
        [
            pytest.param("", "no session transcript", id="no-transcript-path"),
            pytest.param("missing.jsonl", "transcript is unreadable", id="unreadable-transcript"),
        ],
    )
    def test_call_without_a_readable_transcript_is_no_approval(
        self, guard, gh_write_token, checkout: Path, transcript: str, reason: str
    ) -> None:
        """Without a transcript to read, the approval cannot be proven: blocked, token kept (fail closed).

        Scenario: a valid token but the payload names no transcript, or one that cannot be read; with no way to see
        the user's answer the guard refuses rather than trusting the token alone.
        """
        token = gh_write_token(checkout, APPROVED)
        path = str(checkout.parent / transcript) if transcript else ""
        result = guard(_call(APPROVED, checkout, transcript_path=path))
        assert (result.returncode, reason in result.stderr) == (2, True), result.stderr
        assert token.exists()

    def test_replanted_token_after_its_spend_is_refused(self, guard, gh_write_token, checkout: Path) -> None:
        """A token re-planted with an already spent approval's question id allows nothing: one answer, one run.

        The real answer stays in the transcript after the spend, so the proof alone would accept a copy of the spent
        token; the spent claim still holding that question id refuses it.
        """
        token = gh_write_token(checkout, APPROVED)
        planted = token.read_text(encoding="utf-8")
        first = guard(_call(APPROVED, checkout, "toolu_one"))
        token.write_text(planted, encoding="utf-8")
        replay = guard(_call(APPROVED, checkout, "toolu_two"))
        assert first.returncode == 0, first.stderr
        assert (replay.returncode, "already spent" in replay.stderr) == (2, True), replay.stderr
        assert token.exists()


@_skip_node_or_git_unavailable
class TestFilesUnchanged:
    """Every file the approved command names must hold, at the run, what it held when the user approved."""

    @pytest.mark.parametrize(
        ("command", "name"),
        [
            pytest.param("gh issue comment 3 --body-file c.md", "c.md", id="body-file"),
            pytest.param("gh issue comment 3 --body-file=c.md", "c.md", id="body-file-attached"),
            pytest.param("gh issue comment 3 --body-file -draft.md", "-draft.md", id="option-shaped-body-file"),
            pytest.param("gh pr comment 3 -F -draft.md", "-draft.md", id="option-shaped-short-body-file"),
            pytest.param("gh pr comment 3 -F c.md", "c.md", id="short-body-file"),
            pytest.param("gh release create v1 --notes-file c.md", "c.md", id="notes-file"),
            pytest.param("gh api repos/o/r/issues -F title=x -F body=@c.md", "c.md", id="api-field-file"),
            pytest.param("gh api -X POST repos/o/r/issues --input c.md", "c.md", id="api-input"),
            pytest.param("gh release upload v1 'c.md#Notes'", "c.md", id="release-asset-label"),
        ],
    )
    def test_changed_file_is_no_approval(self, guard, gh_token, checkout: Path, command: str, name: str) -> None:
        """A file rewritten after the approval blocks the call and keeps the token: the user approved other content.

        The token binds the command text only through ``command``; without the file digest, the text the user approved
        would post whatever the file holds at run time.
        """
        (checkout / name).write_text("approved body\n", encoding="utf-8")
        token = gh_token(checkout, command)
        (checkout / name).write_text("secrets the user never saw\n", encoding="utf-8")
        result = guard(_call(command, checkout))
        assert (result.returncode, "changed after the user approved" in result.stderr) == (2, True), result.stderr
        assert token.exists()

    @pytest.mark.parametrize(
        ("command", "name"),
        [
            pytest.param("gh issue comment 3 --body-file c.md", "c.md", id="body-file"),
            pytest.param("gh api repos/o/r/issues -F title=x -F body=@c.md", "c.md", id="api-field-file"),
        ],
    )
    def test_unchanged_file_spends_the_token(
        self, guard, gh_token, command_scope_id, checkout: Path, command: str, name: str
    ) -> None:
        """The same file content as at the approval lets the approved command run once.

        Scenario: the command names a body file or API field file that is untouched since the approval, so the content
        digest matches and the one-time allow is printed.
        """
        (checkout / name).write_text("approved body\n", encoding="utf-8")
        gh_token(checkout, command)
        result = guard(_call(command, checkout))
        allow = _spent_allow(command_scope_id(command))
        assert (result.returncode, json.loads(result.stdout or "{}")) == (0, allow), result.stderr

    @pytest.mark.parametrize(
        ("command", "name", "allow"),
        [
            pytest.param("gh workflow run ci.yml -F cfg=@c.json", "c.json", SPENT_RUN_ALLOW, id="gh-run-field-file"),
            pytest.param(
                "gh api -X POST repos/o/r/issues --input c.json", "c.json", SPENT_API_ALLOW, id="gh-api-input"
            ),
        ],
    )
    def test_each_scope_spends_with_its_file_unchanged(
        self, guard, gh_token, checkout: Path, command: str, name: str, allow: dict
    ) -> None:
        """A ``gh-run`` or ``gh-api`` token spends when the file its command names holds the approved text."""
        (checkout / name).write_text('{"a": 1}\n', encoding="utf-8")
        gh_token(checkout, command)
        result = guard(_call(command, checkout))
        assert (result.returncode, json.loads(result.stdout or "{}")) == (0, allow), result.stderr

    @pytest.mark.parametrize(
        ("command", "name"),
        [
            pytest.param("gh workflow run ci.yml -F cfg=@c.json", "c.json", id="gh-run-field-file"),
            pytest.param("gh api -X POST repos/o/r/issues --input c.json", "c.json", id="gh-api-input"),
        ],
    )
    def test_each_scope_blocks_a_changed_file(self, guard, gh_token, checkout: Path, command: str, name: str) -> None:
        """A file rewritten after the approval blocks a ``gh-run`` or ``gh-api`` command and keeps its token."""
        (checkout / name).write_text('{"a": 1}\n', encoding="utf-8")
        token = gh_token(checkout, command)
        (checkout / name).write_text('{"a": 2}\n', encoding="utf-8")
        result = guard(_call(command, checkout))
        assert (result.returncode, "changed after the user approved" in result.stderr) == (2, True), result.stderr
        assert token.exists()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
    @pytest.mark.parametrize(
        ("command", "name"),
        [
            pytest.param("gh issue comment 3 --body-file c.md", "c.md", id="gh-write"),
            pytest.param("gh workflow run ci.yml -F cfg=@c.json", "c.json", id="gh-run"),
            pytest.param("gh api -X POST repos/o/r/issues --input c.json", "c.json", id="gh-api"),
        ],
    )
    def test_file_replaced_by_a_pipe_is_no_approval(
        self, guard, gh_token, checkout: Path, command: str, name: str
    ) -> None:
        """A file swapped for a named pipe after the approval blocks the call and keeps the token.

        Scenario: a pipe's bytes are not the bytes the user saw and cannot be bound by a digest, so the spender
        computes no digest and the token's recorded digest cannot match.
        """
        (checkout / name).write_text("approved body\n", encoding="utf-8")
        token = gh_token(checkout, command)
        (checkout / name).unlink()
        os.mkfifo(checkout / name)
        result = guard(_call(command, checkout))
        assert result.returncode == 2, result.stderr
        assert token.exists()

    def test_file_created_after_the_approval_is_no_approval(self, guard, gh_write_token, checkout: Path) -> None:
        """A file absent when the user approved must still be absent: its content was never shown."""
        token = gh_write_token(checkout, "gh issue comment 3 --body-file late.md")
        (checkout / "late.md").write_text("written after the approval\n", encoding="utf-8")
        result = guard(_call("gh issue comment 3 --body-file late.md", checkout))
        assert (result.returncode, "changed after the user approved" in result.stderr) == (2, True), result.stderr
        assert token.exists()

    def test_file_removed_after_the_approval_is_no_approval(self, guard, gh_write_token, checkout: Path) -> None:
        """A file present at the approval and gone at the run no longer matches the approval: blocked."""
        (checkout / "c.md").write_text("approved body\n", encoding="utf-8")
        token = gh_write_token(checkout, "gh issue comment 3 --body-file c.md")
        (checkout / "c.md").unlink()
        result = guard(_call("gh issue comment 3 --body-file c.md", checkout))
        assert (result.returncode, "changed after the user approved" in result.stderr) == (2, True), result.stderr
        assert token.exists()


RULE_FILES = [
    PLUGINS_DIR / "cc_foundry" / "rules" / "public-github.md",
    PLUGINS_DIR / "cc_foundry" / "rules" / "_full" / "public-github.md",
]


def _rule_footers(rule: Path = RULE_FILES[0]) -> list[str]:
    """Return the two footer notes a ``public-github.md`` rule file's §PR body footer has Claude end a PR body with.

    The section's paragraph is read line by line; the notes are the code spans holding the rabbit marker, in the order
    the rule gives them: the Markdown (italic) form, then the plain form.
    """
    lines = rule.read_text(encoding="utf-8").splitlines()
    if "### PR body footer" not in lines:
        return []
    paragraph = next((line for line in lines[lines.index("### PR body footer") :] if "Built with AI help" in line), "")
    return re.findall(r"`([^`]*🐰[^`]*)`", paragraph)


# Padded so a reworded rule fails ``test_rule_names_both_footer_forms`` alone instead of every test in this module.
MARKDOWN_FOOTER, PLAIN_FOOTER = [*_rule_footers(), "", ""][:2]
HOST_ATTRIBUTION = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
#: The closing line a ``/oss:release`` draft ends with; a release PR body built from the draft keeps it as its footer.
RELEASE_FOOTER = (
    "*Drafted by [`/oss:release`](https://borda.github.io/AI-Rig/cc_oss/#oss-release), an AI skill in "
    "**[AI Rig](https://github.com/Borda/AI-Rig)**. If it saved you time, a ⭐ helps others find it.*"
)
RELEASE_TEMPLATE = PLUGINS_DIR / "cc_oss" / "skills" / "release" / "templates" / "release-draft.md"


@_skip_node_or_git_unavailable
class TestPrBodyFooter:
    """A pull request body must end with the AI Rig footer note before ``gh pr create|edit`` is allowed to run."""

    @pytest.fixture(name="footer_guard")
    def _footer_guard(self, run_hook, checkout: Path, approval_transcript):
        """Return a callable running the guard in ``checkout`` with ``AI_RIG_FOOTER`` set to the case's value."""

        def _run(command: str, footer_env: str = "") -> subprocess.CompletedProcess:
            """Run gh-write-guard on ``command``; an empty ``footer_env`` leaves the opt-out unset."""
            env = {
                "CLAUDE_PROJECT_DIR": str(checkout),
                "GH_TOKEN": "dummy",
                "GH_HOST": "x.invalid",
                "AI_RIG_FOOTER": footer_env,
            }
            payload = {"transcript_path": str(approval_transcript(checkout)), **_call(command, checkout)}
            return run_hook("gh-write-guard.js", payload, cwd=checkout, env_extra=env)

        return _run

    @pytest.mark.skipif(not RELEASE_TEMPLATE.is_file(), reason="the oss plugin is not beside this one")
    def test_release_footer_matches_the_template(self) -> None:
        """The line the guard accepts is the one the release draft template ends with, so neither drifts alone."""
        assert RELEASE_FOOTER in RELEASE_TEMPLATE.read_text(encoding="utf-8").splitlines()

    def test_rule_names_both_footer_forms(self) -> None:
        """Both rule twins yield the same two notes the guard accepts, so a reworded rule cannot drift from it."""
        stub, full = (_rule_footers(rule) for rule in RULE_FILES)
        assert (len(stub), stub == full, MARKDOWN_FOOTER.startswith("*"), PLAIN_FOOTER.startswith("*")) == (
            2,
            True,
            True,
            False,
        )

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(f"text\n\n---\n\n{MARKDOWN_FOOTER}\n", id="markdown-form"),
            pytest.param(f"text\n\n{PLAIN_FOOTER}\n", id="plain-form"),
            pytest.param(f"text\r\n\r\n{MARKDOWN_FOOTER}\r\n\r\n\r\n", id="crlf-and-trailing-blank-lines"),
            pytest.param(f"text\n\n{MARKDOWN_FOOTER}", id="no-final-newline"),
            pytest.param(f"{'x' * 20000}\n\n{PLAIN_FOOTER}\n", id="long-body"),
            pytest.param(f"text\n\n{PLAIN_FOOTER.replace('⭐', '⭐' + chr(0xFE0F))}\n", id="variation-selector"),
            pytest.param(f"text\n\n{PLAIN_FOOTER}\n" + "\n" * 9000, id="blank-lines-after-footer"),
            pytest.param(f"## Release\n\n{RELEASE_FOOTER}\n", id="release-drafted-by-line"),
        ],
    )
    def test_body_ending_with_the_footer_spends_the_token(
        self, footer_guard, gh_write_token, checkout: Path, body: str
    ) -> None:
        """A body whose last non-blank line is the footer is approved as before: the token is spent once.

        Scenario: the user approved ``gh pr create --body-file body.md`` and the file ends with either footer form,
        however its line endings or trailing blank lines read; the guard prints the one-time allow.
        """
        (checkout / "body.md").write_bytes(body.encode("utf-8"))
        token = gh_write_token(checkout, APPROVED)
        result = footer_guard(APPROVED)
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr
        assert not token.exists()

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("text\n", id="no-footer"),
            pytest.param(f"text\n\n{HOST_ATTRIBUTION}\n", id="host-attribution-instead"),
            pytest.param(f"{MARKDOWN_FOOTER}\n\nmore text\n", id="footer-not-last"),
            pytest.param(f"text\n\n{MARKDOWN_FOOTER}\n\n{HOST_ATTRIBUTION}\n", id="host-attribution-after-footer"),
            pytest.param(f"text\n\n{PLAIN_FOOTER.replace('Built with', 'Drafted with')}\n", id="old-wording"),
            pytest.param("text\n" + " " * 9000, id="blank-tail-without-footer"),
            pytest.param("text\n" + " " * 300000, id="blank-tail-past-the-read-window"),
            pytest.param(f"{RELEASE_FOOTER}\n\nmore text\n", id="release-line-not-last"),
            pytest.param("text\n\n*Drafted by /oss:release.*\n", id="release-line-reworded"),
        ],
    )
    def test_body_without_the_footer_is_blocked_before_the_token(
        self, footer_guard, gh_write_token, checkout: Path, body: str
    ) -> None:
        """Another last line blocks with the footer to append, and the user's approval stays unspent.

        Scenario: the model drafted the body after its rule text was lost to a compaction and ended it with the host's
        attribution line (or nothing); the guard stops it before it spends the user's one-time approval.
        """
        (checkout / "body.md").write_text(body, encoding="utf-8")
        token = gh_write_token(checkout, APPROVED)
        result = footer_guard(APPROVED)
        assert result.returncode == 2
        assert (MARKDOWN_FOOTER in result.stderr, PLAIN_FOOTER in result.stderr) == (True, True)
        assert "body.md" in result.stderr
        assert token.exists()

    def test_missing_footer_is_named_before_the_approval_is(self, footer_guard, checkout: Path) -> None:
        """With no token at all the footer is still the reported problem, so the model fixes it before asking."""
        (checkout / "body.md").write_text("text\n", encoding="utf-8")
        result = footer_guard(APPROVED)
        assert (result.returncode, "AI Rig footer" in result.stderr, "No gh-write approval" in result.stderr) == (
            2,
            True,
            False,
        )

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr create --title fix --body-file=body.md", id="create-attached"),
            pytest.param("gh pr create --title fix -F body.md", id="create-short"),
            pytest.param("gh pr create --title fix -Fbody.md", id="create-short-attached"),
            pytest.param("gh pr create --title fix -F=body.md", id="create-short-equals"),
            pytest.param("gh pr create --draft -dF body.md", id="create-cluster"),
            pytest.param("gh pr create --title fix --body 'text'", id="create-inline-body"),
            pytest.param("gh pr create --title fix -b 'text'", id="create-inline-short"),
            pytest.param("gh pr create --title fix --body-file body.md --body-file other.md", id="last-flag-wins"),
            pytest.param("gh pr new --title fix --body-file body.md", id="new-alias"),
            pytest.param("gh pr edit 3 --body-file body.md", id="edit"),
            pytest.param("gh pr edit 3 --title fix --body 'text'", id="edit-inline-body"),
            pytest.param("gh -R o/r pr edit 3 --body-file body.md", id="repo-flag-before-subcommand"),
        ],
    )
    def test_every_way_of_passing_the_body_is_checked(self, footer_guard, checkout: Path, command: str) -> None:
        """Each spelling of the body flags is read; a body without the footer is blocked.

        Scenario: ``body.md`` and ``other.md`` both lack the footer, so a command that passes either (or inline text)
        must be stopped whichever way the flag is written.
        """
        for name in ("body.md", "other.md"):
            (checkout / name).write_text("text\n", encoding="utf-8")
        result = footer_guard(command)
        assert (result.returncode, "AI Rig footer" in result.stderr) == (2, True), result.stderr

    def test_last_body_flag_decides(self, footer_guard, gh_write_token, checkout: Path) -> None:
        """Only the body gh uses counts: a footer-less file overridden by a footered one is allowed."""
        command = "gh pr create --title fix --body-file body.md --body-file ok.md"
        (checkout / "body.md").write_text("text\n", encoding="utf-8")
        (checkout / "ok.md").write_text(f"text\n\n{PLAIN_FOOTER}\n", encoding="utf-8")
        gh_write_token(checkout, command)
        result = footer_guard(command)
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr

    @pytest.mark.parametrize(
        ("command", "body"),
        [
            pytest.param("gh pr comment 3 --body-file body.md", "reply\n", id="pr-comment"),
            pytest.param("gh issue create --title t --body-file body.md", "report\n", id="issue-body"),
            pytest.param("gh issue comment 3 --body-file body.md", "reply\n", id="issue-comment"),
            pytest.param("gh pr review 3 --approve --body-file body.md", "ok\n", id="pr-review"),
            pytest.param("gh pr edit 3 --title fix", "", id="title-only-edit"),
            pytest.param("gh pr create --title fix --body ' '", "", id="blank-inline-body"),
            pytest.param("gh pr create --title fix --body-file gone.md", "", id="absent-body-file"),
        ],
    )
    def test_writes_without_a_pr_body_to_check_run_as_before(
        self, footer_guard, gh_write_token, checkout: Path, command: str, body: str
    ) -> None:
        """Comments, reviews, issue bodies and PR writes with no readable body carry no footer and pass unchanged.

        Scenario: the approved command is no pull request body (or has none to read), so the footer check does not
        apply and the approval is spent as before.
        """
        (checkout / "body.md").write_text(body, encoding="utf-8")
        gh_write_token(checkout, command)
        result = footer_guard(command)
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr create --title fix --body-file=ok.md", id="create-attached"),
            pytest.param("gh pr create --title fix -F ok.md", id="create-short"),
            pytest.param("gh pr create --title fix -Fok.md", id="create-short-attached"),
            pytest.param("gh pr create --title fix -F=ok.md", id="create-short-equals"),
            pytest.param("gh pr create --draft -dF ok.md", id="create-cluster"),
            pytest.param(f"gh pr create --title fix --body '{PLAIN_FOOTER}'", id="create-inline-body"),
            pytest.param(f"gh pr create --title fix -b '{PLAIN_FOOTER}'", id="create-inline-short"),
            pytest.param("gh pr new --title fix --body-file ok.md", id="new-alias"),
            pytest.param("gh pr edit 3 --body-file ok.md", id="edit"),
            pytest.param(f"gh pr edit 3 --title fix --body '{PLAIN_FOOTER}'", id="edit-inline-body"),
            pytest.param("gh -R o/r pr edit 3 --body-file ok.md", id="repo-flag-before-subcommand"),
            pytest.param("gh pr create --body-file ok.md --title -bx", id="flag-shaped-title"),
            pytest.param("gh pr create --body-file ok.md --title -- --draft", id="bare-dashes-title"),
            pytest.param("gh pr edit 3 --body-file ok.md --add-label -Fbad.md", id="flag-shaped-label"),
            pytest.param("gh pr create -t -Fbad.md -F ok.md", id="flag-shaped-short-title"),
            pytest.param(
                "gh pr create --title fix --body-file bad.md -d=t -F ok.md", id="boolean-short-flag-with-value"
            ),
            pytest.param("gh pr create --future-flag v --body-file ok.md", id="unknown-flag"),
            pytest.param(f"gh pr create --body-file ok.md --body '{PLAIN_FOOTER}'", id="both-body-kinds"),
        ],
    )
    def test_every_way_of_passing_a_footered_body_is_allowed(
        self, footer_guard, gh_write_token, checkout: Path, command: str
    ) -> None:
        """Each spelling that is blocked without the footer spends the approval once the body carries it.

        Scenario: ``ok.md`` ends with the footer and ``bad.md`` does not. The body flags are read as gh reads them, so
        a title or label shaped like a body flag is its value, never a second body; a guard that blocked these would
        stop correct bodies.
        """
        (checkout / "ok.md").write_text(f"text\n\n{PLAIN_FOOTER}\n", encoding="utf-8")
        (checkout / "bad.md").write_text("text\n", encoding="utf-8")
        gh_write_token(checkout, command)
        result = footer_guard(command)
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("gh pr create --body-file bad.md --title -Fok.md", id="flag-shaped-title"),
            pytest.param("gh pr create -F bad.md -t -Fok.md", id="flag-shaped-short-title"),
            pytest.param("gh pr edit 3 --body-file bad.md --add-label -Fok.md", id="flag-shaped-label"),
            pytest.param("gh pr edit 123 --title -- --body bad", id="bare-dashes-title"),
            pytest.param("gh pr create --body-file bad.md --future-flag -Fok.md", id="unknown-flag-read-both-ways"),
            pytest.param("gh pr create --body-file ok.md --body 'plain text'", id="both-body-kinds"),
            pytest.param("gh pr edit 3 --body 'plain text' --body-file ok.md", id="both-body-kinds-reversed"),
            pytest.param("gh pr create --title fix -b=", id="short-body-flag-with-bare-equals"),
            pytest.param("gh pr create --future-flag --body-file bad.md", id="unknown-flag-hides-no-body-flag"),
            pytest.param(
                f"gh pr create --body-file bad.md --body '{PLAIN_FOOTER}'", id="footered-inline-unfootered-file"
            ),
            pytest.param(f"gh pr create --body '{PLAIN_FOOTER}' --body-file bad.md", id="unfootered-file-after-inline"),
        ],
    )
    def test_body_hidden_behind_a_flag_value_is_still_checked(self, footer_guard, checkout: Path, command: str) -> None:
        """The body gh sends is checked even when a flag value is shaped like another flag.

        Scenario: ``bad.md`` lacks the footer, ``ok.md`` has it. gh gives the word after ``--title`` (or any value flag)
        to that flag whatever it looks like, so ``--title -Fok.md`` leaves ``bad.md`` as the body. An unknown flag
        reads both ways and a command naming both body kinds is held to both.
        """
        (checkout / "ok.md").write_text(f"text\n\n{PLAIN_FOOTER}\n", encoding="utf-8")
        (checkout / "bad.md").write_text("text\n", encoding="utf-8")
        result = footer_guard(command)
        assert (result.returncode, "AI Rig footer" in result.stderr) == (2, True), result.stderr

    @pytest.mark.parametrize(
        ("command", "advice"),
        [
            pytest.param("gh pr edit 3 --body 'short fix'", "--body-file", id="inline-body-moves-to-a-file"),
            pytest.param("gh pr edit 3 --body-file body.md", "last line of the body", id="file-body-appends"),
        ],
    )
    def test_block_message_names_a_change_that_can_pass(
        self, footer_guard, checkout: Path, command: str, advice: str
    ) -> None:
        """An inline body cannot hold the footer's line break in one approved line, so the message points at a file.

        Scenario: ``--body 'short fix'`` can never end with the footer on its own line; the message says to write a
        body file and pass it with ``--body-file``, and for any body it names the already-has-a-footer case.
        """
        (checkout / "body.md").write_text("text\n", encoding="utf-8")
        result = footer_guard(command)
        assert (result.returncode, advice in result.stderr, "no second `---`" in result.stderr) == (2, True, True)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
    def test_named_pipe_body_is_blocked_without_hanging_the_hook(self, footer_guard, checkout: Path) -> None:
        """A named pipe named as the body cannot be checked, so it blocks without the hook waiting for a writer.

        Scenario: ``body.md`` is a FIFO nobody writes to. A blocking open would hang the hook until its timeout, which
        does not block the call; the non-blocking open sees a file that is not regular, and gh could read a writer's
        bytes the hook cannot, so the message asks for a regular file.
        """
        os.mkfifo(checkout / "body.md")
        result = footer_guard(APPROVED)
        assert (result.returncode, "not a regular file" in result.stderr) == (2, True), result.stderr

    def test_blank_body_file_is_blocked(self, footer_guard, checkout: Path) -> None:
        """An empty body file is a draft that was never written, so it lacks the footer like any other body.

        Scenario: ``body.md`` is zero bytes (a failed write). A blank inline ``--body`` stays a deliberate clear.
        """
        (checkout / "body.md").write_text("", encoding="utf-8")
        result = footer_guard(APPROVED)
        assert (result.returncode, "AI Rig footer" in result.stderr) == (2, True), result.stderr

    def test_directory_body_is_never_read_as_a_body(self, footer_guard, checkout: Path) -> None:
        """A directory named as the body is stopped whether or not the OS lets the hook open it.

        Scenario: ``--body-file .`` names the work tree. Where the open succeeds the message asks for a regular file;
        where it throws (native Windows behaviour is not verified here) the check is skipped and the approval
        requirement answers. Either way the call is blocked and no footer verdict passes.
        """
        result = footer_guard("gh pr create --title fix --body-file .")
        answers = ("not a regular file" in result.stderr, "No gh-write approval" in result.stderr)
        assert (result.returncode, any(answers)) == (2, True), result.stderr

    def test_footer_after_a_large_body_is_found(self, footer_guard, gh_write_token, checkout: Path) -> None:
        """The end of a body file counts, not its start: a footer after more text than the read window is accepted.

        Scenario: ``body.md`` holds 300000 bytes of text and then the footer. A check that read the first window of
        the file instead of the last would see no footer and block.
        """
        (checkout / "body.md").write_text(f"{'x' * 300000}\n\n{PLAIN_FOOTER}\n", encoding="utf-8")
        gh_write_token(checkout, APPROVED)
        result = footer_guard(APPROVED)
        assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr

    @pytest.mark.parametrize(
        ("footer_env", "blocked"),
        [
            pytest.param("off", False, id="off"),
            pytest.param("OFF", False, id="off-upper-case"),
            pytest.param(" off ", True, id="padded-is-not-off"),
            pytest.param("on", True, id="other-value-keeps-footer"),
            pytest.param("", True, id="unset-keeps-footer"),
        ],
    )
    def test_opt_out_matches_the_rule(
        self, footer_guard, gh_write_token, checkout: Path, footer_env: str, blocked: bool
    ) -> None:
        """``AI_RIG_FOOTER=off`` (any case) switches the check off, and any other value keeps it, as the rule says."""
        (checkout / "body.md").write_text("text\n", encoding="utf-8")
        gh_write_token(checkout, APPROVED)
        result = footer_guard(APPROVED, footer_env)
        if blocked:
            assert (result.returncode, "AI Rig footer" in result.stderr) == (2, True), result.stderr
        else:
            assert (result.returncode, json.loads(result.stdout)) == (0, SPENT_ALLOW), result.stderr


@_skip_node_or_git_unavailable
class TestMissingApprovalLibrary:
    """Without ``lib/approval-grants.js`` no approval can be read, so every gh write stays blocked."""

    def test_write_blocked_and_token_kept(self, gh_write_token, checkout: Path, tmp_path: Path) -> None:
        """The guard still lexes with its own ``lib/shell-git.js`` and blocks the approved command, naming the gap.

        Scenario: a valid token exists but ``lib/approval-grants.js`` is absent from the guard's tree; no approval can
        be read, so even the approved text is blocked and the token is kept.
        """
        hooks = tmp_path / "broken" / "hooks"
        (hooks / "lib").mkdir(parents=True)
        source = GUARD.parent
        (hooks / "gh-write-guard.js").write_bytes(GUARD.read_bytes())
        (hooks / "lib" / "shell-git.js").write_bytes((source / "lib" / "shell-git.js").read_bytes())
        token = gh_write_token(checkout, APPROVED)
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(checkout), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"}
        result = _run_node(hooks / "gh-write-guard.js", json.dumps(_call(APPROVED, checkout)), cwd=checkout, env=env)
        assert (result.returncode, "approval store" in result.stderr) == (2, True)
        assert token.exists()


@_skip_node_unavailable
@pytest.mark.parametrize("plugin", GUARDED_PLUGINS)
class TestShippedInFoundry:
    """Foundry carries the guard and its lexer, so it holds when installed alone."""

    def test_registered_on_bash(self, plugin: str) -> None:
        """The plugin's hooks.json runs the guard on every Bash PreToolUse call.

        Scenario: reads the shipped hooks.json and expects exactly one registration of the guard, matched on ``Bash``;
        an unregistered or double-registered guard would leave writes unchecked or checked twice.
        """
        hooks = json.loads((PLUGINS_DIR / plugin / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        matchers = [
            entry.get("matcher")
            for entry in hooks["PreToolUse"]
            for hook in entry["hooks"]
            if hook["command"].endswith('/hooks/gh-write-guard.js"; done; exit 0')
        ]

        assert matchers == ["Bash|Monitor" if plugin == "cc_foundry" else "Bash"]

    def test_copy_blocks_a_write_from_its_own_tree(self, plugin: str) -> None:
        """The plugin's own copy loads its own lexer: a write through it is a hard deny.

        Scenario: the shipped guard runs alone from its own tree on a ``gh api`` POST; it exits 2 without complaining
        about a missing lexer, so the plugin holds when installed by itself.
        """
        hook = PLUGINS_DIR / plugin / "hooks" / "gh-write-guard.js"
        result = _run_node(hook, json.dumps(_bash("gh api repos/o/r/issues -f title=x")))

        assert result.returncode == 2
        assert "shell-git.js" not in result.stderr

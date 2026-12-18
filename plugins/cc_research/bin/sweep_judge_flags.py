"""Read a captured sweep invocation without interpreting goal text as shell source.

Purpose: Keep the output, keep, judge and run handoffs bound to the same invocation across fresh shells. Scope: Only a
file path crosses Git Bash's native argument conversion. The original text stays inside Python. Usage: Run
sweep_judge_flags.py --from-file PATH output to validate and print the invocation digest. Supply the transcript digest
after output, keep, judge or run on later calls. Direct positional arguments still parse judge flags. Outputs: The
selected helper's sentinels and output. Keep items use native TEMP when TMPDIR is unset, while the other sentinels live
beside the shell's capture. Inlined calls leave the owning sweep's compaction contract intact. Failure: Refuse
unreadable or changed input before dispatch and propagate helper failures. Used by: Research sweep entry validation, S3
refreshes and the S5 run handoff.
"""

import hashlib
import os
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_output_within_root import main as check_output
from check_output_within_root import parse_out_flag
from write_sentinel import main as write_sentinel


def main(argv: list[str]) -> int:
    """Validate sweep operands before the judge parser writes any state."""
    if not argv:
        print("usage: sweep_judge_flags.py ARGUMENTS", file=sys.stderr)
        return 2
    arguments = " ".join(argv)
    try:
        _options(arguments)
    except ValueError as exc:
        print(f"! BLOCKED — {exc}", file=sys.stderr)
        return 1
    parser = runpy.run_path(str(Path(__file__).with_name("parse-skill-flags.py")))
    return parser["main"](
        [
            "--flags",
            "skip-validation",
            "--value-flags",
            "hypothesis,out",
            "--keep-state",
            "judge",
            "--inlined",
            "--",
            arguments,
        ]
    )


def _options(arguments: str) -> list[tuple[str, str]]:
    """Keep raw option spans so goal punctuation cannot alter path quoting or supply keep items."""
    parser = runpy.run_path(str(Path(__file__).with_name("parse-skill-flags.py")))
    tokens = iter(parser["_TOKEN_RE"].finditer(arguments))
    options = []
    for token in tokens:
        word = token.group()
        if word == "--":
            break
        if not word.startswith("--"):
            continue
        name, separator, value = word.partition("=")
        if name in {"--out", "--hypothesis", "--keep"}:
            if not separator:
                operand = next(tokens, None)
                if operand is not None:
                    value = operand.group()
                    word = arguments[token.start() : operand.end()]
            if not value or (value.startswith("-") and value != "-"):
                raise ValueError(f"{name} requires a value before the next option")
        options.append((name, word))
    return options


def _run_arguments(program: str, options: list[tuple[str, str]]) -> str:
    """Replace the goal with the validated output path and retain only options forwarded to run."""
    if '"' in program:
        raise ValueError("cannot quote program path for run")
    forwarded = [f'"{program}"' if any(char.isspace() for char in program) else program]
    switches = {"--team", "--codex", "--researcher", "--architect", "--journal"}
    for name, word in options:
        if name in {"--hypothesis", "--keep", "--compute", "--colab"} or word in switches:
            forwarded.append(word)
    result = " ".join(forwarded)
    if "<program path>" in result or "<forwarded flags verbatim>" in result:
        raise ValueError("unresolved run arguments")
    if "\n" in result or "\r" in result:
        raise ValueError("multiline run arguments")
    return result


def _dispatch(path: Path, session: str, arguments: str, action: str) -> int:
    """Write only the requested handoff, keeping native TEMP for sweep's compaction contract."""
    if action != "keep":
        os.environ["TMPDIR"] = str(path.parent)
    if action == "judge":
        return main([arguments])
    options = _options(arguments)
    keep = next((text for name, text in options if name == "--keep"), "")
    if action == "keep":
        helper = Path(__file__).with_name("extract-keep-flag.py")
        return runpy.run_path(str(helper))["main"]([str(helper), "sweep", keep, "--inlined"])

    output = next((text for name, text in options if name == "--out"), "")
    if action == "output":
        return check_output([f"--parse-out={output}", "--sentinel", "sweep-out-path"])
    if action == "run":
        forwarded = _run_arguments(parse_out_flag(output) or "program.md", options)
        # R1 must never search a program or hypothesis path for keep text.
        keep_path = path.with_name(f"sweep-run-keep-{session}")
        destination = path.with_name(f"sweep-run-args-{session}")
        return write_sentinel([str(keep_path), "--", keep]) or write_sentinel([str(destination), "--", forwarded])
    return 2


def _from_file(argv: list[str]) -> int:
    """Check the captured bytes before letting any helper consume them or replace session state."""
    if len(argv) not in (2, 3):
        return 2
    filename, action = argv[:2]
    expected = argv[2] if len(argv) == 3 else None
    path = Path(filename)
    try:
        session = os.environ.get("CSID")
        if not session or path.name != f"sweep-arguments-{session}" or path.is_symlink() or not path.is_file():
            raise ValueError("original sweep arguments missing")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected != digest and (expected is not None or action != "output"):
            raise ValueError("sweep arguments changed since entry")
        # The quoted heredoc adds exactly one LF, even for an invocation ending in a newline.
        if not raw.endswith(b"\n") or b"\0" in raw:
            raise ValueError("invalid sweep argument capture")
        status = _dispatch(path, session, raw[:-1].decode("utf-8"), action)
        if action == "output" and not status and not expected:
            print(f"SWEEP_ARGUMENTS_SHA256={digest}")
        return status
    except (OSError, ValueError) as exc:
        print(f"! BLOCKED — {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", newline="\n")
    if sys.argv[1:2] == ["--from-file"] and len(sys.argv) > 2:
        sys.exit(_from_file(sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))

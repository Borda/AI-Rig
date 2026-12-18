"""Check whether two recorded research runs refer to the same program.

Purpose: Prevent a retrospective from comparing runs after a program was     replaced or its goal changed, even when
both runs used the same path. Scope: Read the two state files through the existing bounded state loader.     Compare the
recorded program path, goal and digest in order. Only strings     or absent values can agree. Metric and direction
checks remain in T2. Usage: python -I retro_identity.py FIRST_STATE SECOND_STATE Outputs: Print warnings for shared
missing or empty fields to stdout. Write     no files and print nothing for a fully verified match. Failure: Report the
first unreadable state or mismatched field and exit 1.     Wrong argument count exits 2. Used by: The research retro
skill before analysing a comparison run.
"""

import sys
from pathlib import Path

# Isolated execution omits the plugin bin directory from the module search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_state_field import _load_state_dict


def main(argv: list[str]) -> int:
    """Check both states and stop at the first unverified difference."""
    if len(argv) != 2:
        print("usage: retro_identity.py FIRST_STATE SECOND_STATE", file=sys.stderr)
        return 2
    states = []
    for path in argv:
        state, reason = _load_state_dict(path)
        if state is None:
            print(f"! BLOCKED — retro T2: cannot read {path}: {reason}")
            return 1
        states.append(state)
    for field in ("program_file", "goal", "program_sha256"):
        first, second = (state.get(field) for state in states)
        if any(value is not None and not isinstance(value, str) for value in (first, second)) or first != second:
            print(f"! BLOCKED — Cannot compare runs of different programs ({field}): {first!r} vs {second!r}")
            return 1
        if not first:
            print(f"⚠ neither run records {field} — program identity unverified")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main(sys.argv[1:]))

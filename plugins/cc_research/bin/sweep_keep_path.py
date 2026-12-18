"""Locate the native sweep keep file and the shell's temporary directory.

Purpose: Return the same session path the contract writer reads for sweep keep items. Scope: Resolve only the native
keep file or return the shell directory passed as a native path by Git Bash. These directories can differ when TMPDIR is
unset. Usage: Run python -I sweep_keep_path.py with CSID exported and the original TMPDIR environment of the keep
writer. Pass --shell-temp DIR to resolve the shell directory for shared prompt loading instead. Outputs: Print the path
as one UTF-8 line. This resolver changes no files. Failure: Exit 1 on an invalid session or unavailable directory so
sweep can still clear the other handoffs. Used by: Research sweep entry, judge refresh, run and exit cleanup blocks.
"""

import sys
from pathlib import Path

# Isolated Python omits the plugin's bin directory from the module search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from write_skill_contract import _sentinel_path


def main() -> int:
    """Resolve the native keep path before Git Bash supplies its own temporary directory."""
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--shell-temp":
            # MSYS translates a standalone path argument for native Python, unlike a shell variable.
            path = Path(sys.argv[2])
            if not path.is_absolute() or not path.is_dir():
                raise ValueError("unavailable shell temporary directory")
        else:
            path = _sentinel_path("sweep-keep-items")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"sweep_keep_path: {exc}", file=sys.stderr)
        return 1
    print(path.as_posix())
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())

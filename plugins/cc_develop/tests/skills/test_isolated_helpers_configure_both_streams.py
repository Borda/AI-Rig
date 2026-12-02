"""Guard the CLI stream setup used by helpers that emit non-ASCII text."""

import ast
from pathlib import Path

_BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
_STREAMS = {"sys.stdout", "sys.stderr"}
_OUTPUT_CALLS = {"print", "sys.stdout.write", "sys.stderr.write", "sys.stdout.buffer.write", "sys.stderr.buffer.write"}


def _prints_non_ascii(tree: ast.Module) -> bool:
    """Find non-ASCII literals in arguments to stdout or stderr calls."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or ast.unparse(node.func) not in _OUTPUT_CALLS:
            continue
        if any(
            isinstance(value, ast.Constant) and isinstance(value.value, str) and not value.value.isascii()
            for arg in node.args
            for value in ast.walk(arg)
        ):
            return True
    return False


def _reconfigure_receivers(statements: list[ast.stmt]) -> set[str]:
    """Read direct and loop-based stream setup from CLI startup statements."""
    receivers = set()
    for statement in statements:
        if isinstance(statement, ast.If) and (
            ast.unparse(statement.test) == "__name__ == '__main__'"
            or (isinstance(statement.test, ast.Call) and ast.unparse(statement.test.func) == "hasattr")
        ):
            receivers.update(_reconfigure_receivers(statement.body))
        elif isinstance(statement, ast.For) and isinstance(statement.iter, ast.Tuple):
            if ast.unparse(statement.target) in _reconfigure_receivers(statement.body):
                receivers.update(ast.unparse(item) for item in statement.iter.elts)
        elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            function = statement.value.func
            if isinstance(function, ast.Attribute) and function.attr == "reconfigure":
                receivers.add(ast.unparse(function.value))
    return receivers


def _missing_streams(path: Path) -> set[str]:
    """Return streams without setup for a helper that emits a Unicode literal."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    if not _prints_non_ascii(tree):
        return set()
    configured = _reconfigure_receivers(tree.body)
    entry = next(
        (node for node in tree.body if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"),
        None,
    )
    if entry and len(entry.body) == 1 and isinstance(entry.body[0], ast.Expr):
        # A guard that dispatches directly to a local entry function may configure streams there.
        calls = {
            node.func.id
            for node in ast.walk(entry.body[0])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in calls:
                configured.update(_reconfigure_receivers(node.body[:3]))
    return _STREAMS - configured


def test_helpers_printing_non_ascii_configure_both_streams() -> None:
    """Keep local console encodings from corrupting an isolated helper's output."""
    missing = {path.name: streams for path in sorted(_BIN_DIR.glob("*.py")) if (streams := _missing_streams(path))}
    assert not missing, f"Missing CLI stream setup: {missing}"

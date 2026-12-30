"""Names bound by ``from module import *`` reach the module that defines them.

Each project is indexed through the public ``scan`` entry point. A call or import that only works because of a star
import must appear in the index, and one that no indexed module can explain must not be invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _scan_helpers import IGNORE_RUNNER_THREAD_FORK_WARNING, write_tree
from codemap_py.graph import incremental_scan, scan

_CORE = (
    "def price(x):\n    return x\n\n\n"
    "def _hidden(x):\n    return x\n\n\n"
    "class Money:\n    def add(self, other):\n        return self\n"
)
_CLOCK = {
    "clock/__init__.py": 'from . import rules\n\n__all__ = ["rules"]\n',
    "clock/rules.py": "def assess(x):\n    return x\n",
    "clock/desk.py": "from clock import *\n\n\ndef quote():\n    return rules.assess(1)\n",
}


def _module(index: dict, name: str) -> dict:
    """Return one module entry."""
    return next(module for module in index["modules"] if module["name"] == name)


def _calls(index: dict, module: str) -> set[tuple[str, str]]:
    """Return ``(target, rule)`` of every inferred edge leaving *module*."""
    symbols = _module(index, module)["symbols"]
    return {(edge["target"], edge["inferred"]) for s in symbols for edge in s["calls"] if "inferred" in edge}


@IGNORE_RUNNER_THREAD_FORK_WARNING
@pytest.mark.parametrize(
    ("consumer", "expected"),
    [
        pytest.param(
            "from shop.core import *\n\n\ndef f():\n    return price(1)\n",
            ("shop.core::price", "star"),
            id="direct",
        ),
        pytest.param(
            "from .core import *\n\n\ndef f():\n    return price(1)\n",
            ("shop.core::price", "star"),
            id="relative",
        ),
        pytest.param(
            "from shop.api import *\n\n\ndef f():\n    return price(1)\n",
            ("shop.core::price", "star"),
            id="nested-star",
        ),
        pytest.param(
            "from shop.api import price\n\n\ndef f():\n    return price(1)\n",
            ("shop.core::price", "star"),
            id="named-import-of-star-reexport",
        ),
        pytest.param(
            "from shop.core import *\n\n\ndef f(m: Money):\n    return m.add(1)\n",
            ("shop.core::Money.add", "annotation"),
            id="annotated-parameter",
        ),
        pytest.param(
            "from shop.core import *\n\n\ndef f():\n    m = Money()\n    return m.add(1)\n",
            ("shop.core::Money.add", "constructor"),
            id="constructed-local",
        ),
    ],
)
def test_star_bound_call_reaches_definition(tmp_path: Path, consumer: str, expected: tuple[str, str]) -> None:
    """A call through a star-bound name gains an inferred edge to the defining symbol."""
    write_tree(
        tmp_path,
        {
            "shop/__init__.py": "",
            "shop/core.py": _CORE,
            "shop/api.py": "from .core import *\n",
            "shop/use.py": consumer,
        },
    )

    assert expected in _calls(scan(tmp_path), "shop.use")


@IGNORE_RUNNER_THREAD_FORK_WARNING
@pytest.mark.parametrize(
    "consumer",
    [
        pytest.param("from numpy import *\n\n\ndef f():\n    return price(1)\n", id="unindexed-provider"),
        pytest.param("from shop.core import *\n\n\ndef f():\n    return _hidden(1)\n", id="private-name"),
        pytest.param("from shop.core import *\n\n\ndef f():\n    return len('a')\n", id="builtin"),
        pytest.param(
            "from shop.core import *\n\n\ndef price(x):\n    return x\n\n\ndef f():\n    return price(1)\n",
            id="own-definition-wins",
        ),
        pytest.param("from shop.loop import *\n\n\ndef f():\n    return price(1)\n", id="import-cycle"),
    ],
)
def test_unexplained_name_gets_no_edge(tmp_path: Path, consumer: str) -> None:
    """A name that no indexed provider exposes stays unresolved instead of being guessed."""
    write_tree(
        tmp_path,
        {
            "shop/__init__.py": "",
            "shop/core.py": _CORE,
            "shop/loop.py": "from shop.use import *\n",
            "shop/use.py": consumer,
        },
    )

    assert _calls(scan(tmp_path), "shop.use") == set()


@IGNORE_RUNNER_THREAD_FORK_WARNING
@pytest.mark.parametrize(
    ("package", "imported"),
    [
        pytest.param('from . import rules\n\n__all__ = ["rules"]\n', True, id="listed-in-all"),
        pytest.param('__all__ = ["rules"]\n', True, id="listed-without-import"),
        pytest.param("from . import rules\n", True, id="imported-by-package"),
        pytest.param("", False, id="not-exposed"),
    ],
)
def test_star_import_links_exposed_submodule(tmp_path: Path, package: str, imported: bool) -> None:
    """Star-importing a package links the submodules it exposes, and only those."""
    write_tree(tmp_path, {**_CLOCK, "clock/__init__.py": package})

    desk = _module(scan(tmp_path), "clock.desk")

    assert ("clock.rules" in desk["direct_imports"]) is imported


@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_call_through_star_bound_submodule(tmp_path: Path) -> None:
    """``rules.assess()`` reaches the submodule's function when only a star import binds ``rules``."""
    write_tree(tmp_path, _CLOCK)

    assert _calls(scan(tmp_path), "clock.desk") == {("clock.rules::assess", "star")}


@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_incremental_scan_matches_full_scan(tmp_path: Path) -> None:
    """Editing only the provider updates the unchanged consumer exactly as a full scan would."""
    write_tree(tmp_path, _CLOCK)
    old = scan(tmp_path)
    (tmp_path / "clock/__init__.py").write_text("__all__ = []\n", encoding="utf-8")

    incremental = incremental_scan(tmp_path, old)

    assert _module(incremental, "clock.desk") == _module(scan(tmp_path), "clock.desk")
    assert "clock.rules" not in _module(incremental, "clock.desk")["direct_imports"]

"""Fixtures for the Colab helper tests: a fresh checkout wired to a simulated Colab server."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))


def _load_bin_modules() -> None:
    """Load the two shipped ``bin/`` modules into ``sys.modules`` so tests import them by name."""
    for name in ("colab_vm_runner", "colab_run"):
        if name in sys.modules:
            continue
        spec = importlib.util.spec_from_file_location(name, _TESTS_DIR.parent / "bin" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = module
        spec.loader.exec_module(module)  # type: ignore[union-attr]


_load_bin_modules()

from _colab_fakes import Harness, make_harness  # noqa: E402  (needs the modules loaded above)


def pytest_configure(config: pytest.Config) -> None:
    """Register the selectors these tests use, so a run from the installed plugin knows them."""
    config.addinivalue_line("markers", "installed_plugin: runs from the installed plugin without the repository")
    config.addinivalue_line("markers", "packaging: build, install and payload contracts")


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    """Return a checkout, signed-in home, session transcript location and fake Colab for one test."""
    return make_harness(tmp_path.resolve())


@pytest.fixture
def ready(harness: Harness) -> Harness:
    """Return a harness that is approved, allocated and synced with the committed snapshot."""
    harness.ready()
    return harness


@pytest.fixture
def harness_factory(tmp_path: Path) -> Callable[..., Harness]:
    """Return a callable building a harness with changed attributes (platform, uvx, cuda_lines)."""

    def _build(**changes: object) -> Harness:
        """Build one harness with the given attribute changes."""
        return make_harness(tmp_path.resolve(), **changes)

    return _build

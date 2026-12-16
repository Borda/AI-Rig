"""Pin the per-modality split of the kaggle sample-display branches behind one small dispatch index."""

from __future__ import annotations

import colorsys
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

_PLUGIN = Path(__file__).resolve().parents[2]
_MODES = _PLUGIN / "skills/kaggle/modes"
_BRANCHES = ["image", "image-3d", "tabular", "point-cloud"]
_BASH = shutil.which("bash")


def _lines(path: Path) -> list[str]:
    """Read one shipped file as lines, keeping its structure for per-line predicates."""
    return path.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("name", _BRANCHES)
def test_branch_file_has_consumer_header_one_heading_and_balanced_fences(name: str) -> None:
    """Each branch file is a self-contained set of cells with the shared-file header the orphan check reads."""
    lines = _lines(_MODES / f"modality-{name}.md")
    assert lines[0] == f"<!-- file: modality-{name}.md — consumers: modality-dispatch.md -->"
    headings = [line for line in lines if line.startswith("### ")]
    assert len(headings) == 1
    assert headings[0].startswith(f"### `{name}`")
    assert sum(line.startswith("```") for line in lines) % 2 == 0


def test_index_names_every_branch_basename_with_one_fixed_block_each() -> None:
    """The index stays small and loads one branch per fixed block, never a placeholder-built file name."""
    text = "\n".join(_lines(_MODES / "modality-dispatch.md"))
    assert "### `" not in text
    for name in _BRANCHES:
        assert text.count(f'cat "$PLUGIN_ROOT/skills/kaggle/modes/modality-{name}.md"  # timeout: 5000') == 1
    assert "<" not in "".join(line for line in text.splitlines() if line.startswith("cat "))


def test_index_maps_the_fact_table_vocabulary_to_branches() -> None:
    """The Step 2 value `image-2d` reaches the `image` branch; unmatched values are stated, not guessed."""
    text = "\n".join(_lines(_MODES / "modality-dispatch.md"))
    assert "`image-2d` and `image` → `modality-image.md`" in text
    assert "`time-series` has no pre-built branch" in text


def _mask_style(labels: list[int], dtype: str) -> tuple[list[object], list[int]]:
    """Run the mask color selection and record indices delivered directly to the colormap."""
    lines = _lines(_MODES / "modality-image-3d.md")
    start = next(i for i, line in enumerate(lines) if line.startswith("_MASK_LABELS ="))
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("def show_volume"))
    recorded = []

    def colormap(colors: object):
        """Stand in for Matplotlib's integer lookup with a signed, full-width index array."""
        recorded.extend(colors)
        return lambda indices: np.asarray(indices)

    mask = np.array([[*labels, labels[0]]], dtype=dtype)
    sampler = SimpleNamespace(get_cmap=lambda _name: lambda points: np.minimum(points * 256, 255).astype(int))
    scope = {"plt": sampler, "colorsys": colorsys, "np": np, "mask_vol": mask, "ListedColormap": colormap}
    exec("\n".join(lines[start:end]), scope)  # noqa: S102 - shipped notebook lines under test
    assert any("ax.imshow(mask_colors(msl)," in line for line in lines)
    indices = scope["mask_colors"](np.array(labels, dtype=dtype))
    assert np.issubdtype(indices.dtype, np.integer)
    return recorded, indices.tolist()


@pytest.mark.parametrize(
    ("labels", "dtype"),
    [
        pytest.param([0], "uint8", id="single-label"),
        pytest.param([0, 1, 2, 3], "uint8", id="named-colors"),
        pytest.param([0, 1, 2, 3, 4], "uint8", id="more-labels-than-named-colors"),
        pytest.param([0, 127, 200, 255], "uint8", id="sparse-labels-near-dtype-limit"),
        pytest.param([-1, 0, 7], "int16", id="negative-ignore-label"),
        pytest.param(list(range(40)), "int32", id="many-instances"),
        pytest.param(list(range(257)), "int32", id="beyond-default-color-table"),
        pytest.param(list(range(32769)), "int32", id="rank-beyond-signed-short"),
        pytest.param([2**53, 2**53 + 1], "uint64", id="adjacent-ids-above-float64-precision"),
        pytest.param([0, 2**63, 2**63 + 1, 2**64 - 1], "uint64", id="ids-near-uint64-limit"),
    ],
)
def test_volume_mask_gives_each_label_one_color(labels: list[int], dtype: str) -> None:
    """Every distinct label falls in its own color bin, so the viewer opens for any label count or spacing.

    Direct integer indexing preserves the label rank without narrowing it to a signed short.
    """
    colors, bins = _mask_style(labels, dtype)

    assert len(colors) == len(set(colors)) == len(labels)
    assert bins == list(range(len(labels)))


@pytest.mark.skipif(_BASH is None, reason="bash is required to run the shipped load blocks")
@pytest.mark.parametrize("name", _BRANCHES)
def test_branch_block_prints_only_its_own_branch(name: str) -> None:
    """Running the one matching block prints that branch and none of the others."""
    lines = _lines(_MODES / "modality-dispatch.md")
    start = next(i for i, line in enumerate(lines) if line == f"`{name}`:")
    block_start = next(i for i in range(start, len(lines)) if lines[i] == "```bash") + 1
    block_end = next(i for i in range(block_start, len(lines)) if lines[i] == "```")
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(), "TEST_PYTHON": Path(sys.executable).as_posix()}
    script = 'python() { "$TEST_PYTHON" "$@"; }\n' + "\n".join(lines[block_start:block_end])

    result = subprocess.run(
        [_BASH, "-c", script], env=env, capture_output=True, text=True, encoding="utf-8", check=False, timeout=30
    )

    assert result.returncode == 0, result.stderr
    assert f"### `{name}`" in result.stdout
    assert sum(line.startswith("### ") for line in result.stdout.splitlines()) == 1


def _python_cell(path: Path, marker: str) -> str:
    """Return the code of the first fenced Python cell in ``path`` that has ``marker`` on one of its lines."""
    current: list[str] | None = None
    for line in _lines(path):
        if line == "```python":
            current = []
        elif line == "```" and current is not None:
            if any(marker in item for item in current):
                return "\n".join(current)
            current = None
        elif current is not None:
            current.append(line)
    raise AssertionError(f"No Python cell contains {marker!r}")


class _Axis:
    """Records whether a notebook cell drew into one subplot and whether it hid it."""

    def __init__(self) -> None:
        self.drawn = False
        self.hidden = False

    def imshow(self, _image: object) -> None:
        self.drawn = True

    def set_title(self, *_args: object, **_kwargs: object) -> None:
        """Accept the title call of the shipped cell."""

    def axis(self, _state: str) -> None:
        self.hidden = True


class _Frame:
    """A table double whose ``sample`` raises like pandas when asked for more rows than it holds."""

    def __init__(self, count: int) -> None:
        self.rows = [{"image_id": f"{index}.png", "label": index} for index in range(count)]

    def __len__(self) -> int:
        return len(self.rows)

    def sample(self, count: int) -> _Frame:
        if count > len(self.rows):
            raise ValueError("Cannot take a larger sample than population when 'replace=False'")
        return _Frame(count)

    def iterrows(self) -> object:
        return enumerate(self.rows)


@pytest.mark.parametrize("rows", [0, 1, 5, 9, 12])
def test_image_grid_shows_every_row_of_a_table_shorter_than_the_default(rows: int) -> None:
    """A valid table with fewer than nine images displays all of them and leaves no empty frame behind."""
    axes: list[_Axis] = []

    def subplots(n_rows: int, n_cols: int, figsize: object) -> tuple[None, np.ndarray]:
        grid = np.empty(n_rows * n_cols, dtype=object)
        for index in range(grid.size):
            grid[index] = _Axis()
        axes.extend(grid)
        return None, grid.reshape(n_rows, n_cols)

    plt = SimpleNamespace(subplots=subplots, imread=lambda _path: 0, tight_layout=lambda: None, show=lambda: None)
    code = _python_cell(_MODES / "modality-image.md", "def show_images")
    scope = {"plt": plt, "os": os, "PATH_DATASET": "data", "df_train": _Frame(rows)}
    exec(code, scope)  # noqa: S102 - shipped notebook cell under test

    assert sum(axis.drawn for axis in axes) == min(9, rows)
    assert all(axis.drawn or axis.hidden for axis in axes)


@pytest.mark.parametrize(
    ("columns", "heatmaps"),
    [
        pytest.param([], 0, id="categorical-only-table"),
        pytest.param(["a"], 1, id="one-numeric-column"),
        pytest.param([f"c{index}" for index in range(20)], 1, id="twenty-numeric-columns"),
        pytest.param([f"c{index}" for index in range(21)], 0, id="more-than-twenty-numeric-columns"),
    ],
)
def test_tabular_correlation_cell_skips_what_it_cannot_draw(
    monkeypatch: pytest.MonkeyPatch, columns: list[str], heatmaps: int
) -> None:
    """The heatmap is drawn for one to twenty numeric columns and skipped otherwise, never fed an empty matrix."""
    drawn: list[object] = []

    def heatmap(matrix: object, **_kwargs: object) -> None:
        if not matrix:
            raise ValueError("zero-size array to reduction operation which has no identity")
        drawn.append(matrix)

    monkeypatch.setitem(sys.modules, "seaborn", SimpleNamespace(heatmap=heatmap))

    class _Table:
        def select_dtypes(self, _kind: str) -> object:
            return SimpleNamespace(columns=SimpleNamespace(tolist=lambda: columns))

        def __getitem__(self, _cols: object) -> object:
            return SimpleNamespace(corr=lambda: list(columns))

    plt = SimpleNamespace(
        subplots=lambda *_args, **_kwargs: (None, SimpleNamespace(set_title=lambda _text: None)),
        tight_layout=lambda: None,
        show=lambda: None,
    )
    code = _python_cell(_MODES / "modality-tabular.md", "sns.heatmap")
    exec(code, {"plt": plt, "df_train": _Table()})  # noqa: S102 - shipped notebook cell under test

    assert len(drawn) == heatmaps

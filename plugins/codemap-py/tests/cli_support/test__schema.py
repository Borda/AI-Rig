"""Tests for ``bin/_schema.py`` — index data contract: version, enum values, call-resolution set."""

from __future__ import annotations

import json
from enum import Enum

import pytest
from _schema import (
    DEAD_SYMBOL_MIN_VER,
    DOCSTRING_MIN_VER,
    IMPORT_GROUPS_MIN_VER,
    MOCK_PATCHES_MIN_VER,
    SCAN_VERSION,
    SPHINX_XREFS_MIN_VER,
    UNCOVERED_MIN_VER,
    VALID_CALL_RESOLUTIONS,
    EntityType,
    Resolution,
    SymbolType,
)


class TestSchemaStringEnums:
    """Persisted-schema enum types retain their plain-string JSON contract."""

    @pytest.mark.parametrize(
        ("enum_type", "values"),
        [
            pytest.param(EntityType, ["pkg", "test", "docs", "example"], id="entity-type"),
            pytest.param(SymbolType, ["class", "function", "method"], id="symbol-type"),
            pytest.param(Resolution, ["import", "local", "self", "builtin", "star", "unresolved"], id="resolution"),
        ],
    )
    def test_direct_str_enum_base_serializes_as_values(self, enum_type: type[Enum], values: list[str]) -> None:
        """Schema enums use Python 3.10-compatible base classes and original wire values.

        Each enum must derive directly from ``(str, Enum)`` and dump to its original JSON strings, in declaration order,
        so previously written indexes keep loading.
        """
        assert enum_type.__bases__ == (str, Enum)
        assert json.loads(json.dumps(list(enum_type))) == values


class TestValidCallResolutions:
    """Validate the call-resolution schema and its exclusions."""

    @pytest.mark.parametrize(
        ("member", "valid"),
        [
            pytest.param(Resolution.IMPORT, True, id="import-cross-module-included"),
            pytest.param(Resolution.LOCAL, True, id="local-same-file-included"),
            pytest.param(Resolution.SELF, True, id="self-method-to-method-included"),
            pytest.param(Resolution.BUILTIN, False, id="builtin-outside-project-excluded"),
            pytest.param(Resolution.STAR, False, id="star-unresolvable-excluded"),
            pytest.param(Resolution.UNRESOLVED, False, id="unresolved-no-graph-info-excluded"),
        ],
    )
    def test_membership(self, member: Resolution, valid: bool) -> None:
        """Only resolutions that carry call-graph information are valid call edges.

        IMPORT, LOCAL and SELF link two project functions; BUILTIN, STAR and UNRESOLVED do not, so graph queries must
        never see them.
        """
        assert (member in VALID_CALL_RESOLUTIONS) is valid


class TestScanVersion:
    """The persisted schema generation changes only on purpose."""

    def test_generation_is_pinned(self) -> None:
        """Relative persisted coordinates and source fingerprints require a new generation.

        A deliberate pin: changing the schema version must update this test together with the index-staleness logic.
        """
        assert SCAN_VERSION == 16


class TestPerFeatureVersionConstants:
    """Per-feature min-version constants keep their ordering."""

    def test_sphinx_before_dead_symbol(self) -> None:
        """Dead-symbol depends on sphinx_xref_count — its min version must be higher."""
        assert SPHINX_XREFS_MIN_VER < DEAD_SYMBOL_MIN_VER

    def test_v4_constants_equal(self) -> None:
        """v4.1–v4.4 all require the same index version."""
        assert MOCK_PATCHES_MIN_VER == UNCOVERED_MIN_VER == IMPORT_GROUPS_MIN_VER == DOCSTRING_MIN_VER

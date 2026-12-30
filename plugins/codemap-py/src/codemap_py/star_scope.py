"""Find what a name brought in by ``from module import *`` refers to, using the whole index.

A star import binds names that the importing file never spells out, so the per-file scan can only record "came from some
star import". This module follows such a name into the indexed modules: to a symbol defined there, to a submodule the
package exposes, or through further star imports and plain re-exports. A name that no indexed module defines stays
unresolved.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["StarScope"]


@dataclass
class StarScope:
    """Indexed modules by name, with the star-import lookups over them.

    Lookups return ``module::symbol`` for a symbol, a plain dotted name for a module, and ``None`` when unresolved.

    Attributes:
        modules: successfully parsed module entries by dotted name.
        top_level: top-level class and function names of each module.
    """

    modules: dict[str, dict]
    top_level: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def build(cls, modules: list[dict]) -> StarScope:
        """Index the ``ok`` entries of *modules*.

        Examples:
            >>> scope = StarScope.build([
            ...     {"name": "lib.core", "status": "ok", "symbols": [{"qualified_name": "price"}]},
            ...     {"name": "lib.api", "status": "ok", "star_imports": ["lib.core"]},
            ...     {"name": "use", "status": "ok", "star_imports": ["lib.api"]}])
            >>> scope.starred("use", "price"), scope.member("lib.api", "price"), scope.starred("use", "other")
            ('lib.core::price', 'lib.core::price', None)
        """
        ok = {module["name"]: module for module in modules if module.get("status") == "ok"}
        names = {
            name: {s["qualified_name"] for s in entry.get("symbols", []) if "." not in s["qualified_name"]}
            for name, entry in ok.items()
        }
        return cls(ok, names)

    def providers(self, module: str) -> list[str]:
        """Return the indexed modules that *module* star-imports, last import first because it wins.

        A bare import in a script directory names a sibling whose indexed name is longer; the import-edge passes already
        added that longer name to ``direct_imports``, so a single matching suffix identifies it.
        """
        entry = self.modules.get(module, {})
        found: list[str] = []
        for base in reversed(entry.get("star_imports") or []):
            if base in self.modules:
                found.append(base)
                continue
            longer = [n for n in entry.get("direct_imports", []) if n in self.modules and n.endswith(f".{base}")]
            if len(longer) == 1:
                found.append(longer[0])
        return found

    def member(self, module: str, name: str, trail: frozenset[tuple[str, str]] = frozenset()) -> str | None:
        """Return what the attribute *name* of an indexed *module* refers to."""
        entry = self.modules.get(module)
        if entry is None or (module, name) in trail:
            return None
        trail = trail | {(module, name)}
        if name in self.top_level[module]:
            return f"{module}::{name}"
        alias = (entry.get("symbol_aliases") or {}).get(name)
        if alias is not None:
            origin, _, original = alias.partition("::")
            submodule = f"{origin}.{original}"
            return self.member(origin, original, trail) or (submodule if submodule in self.modules else None)
        if f"{module}.{name}" in self.modules:
            return f"{module}.{name}"
        return self.starred(module, name, trail)

    def starred(self, module: str, name: str, trail: frozenset[tuple[str, str]] = frozenset()) -> str | None:
        """Return what *name* refers to in *module* when one of its star imports binds it.

        A provider whose ``__all__`` lists the name comes first. The second pass also accepts a provider whose recorded
        ``__all__`` omits it, because the scanner reads only the first static assignment and an ``__all__ +=`` may add
        it; losing that caller would be worse than naming it as inferred.
        """
        providers = self.providers(module)
        for listed in (True, False):
            for base in providers:
                exports = self.modules[base].get("exports")
                exposed = not name.startswith("_") if exports is None else name in exports
                if exposed is listed and (listed or exports is not None):
                    found = self.member(base, name, trail)
                    if found is not None:
                        return found
        return None

    def follow(self, root: str | None, rest: str) -> tuple[str, str] | None:
        """Walk the dotted *rest* from *root* through modules; return the symbol reached and what remains after it.

        Examples:
            >>> scope = StarScope.build([{"name": "p", "status": "ok"},
            ...     {"name": "p.rules", "status": "ok", "symbols": [{"qualified_name": "Rate"}]}])
            >>> scope.follow("p", "rules.Rate.of"), scope.follow("p", "rules")
            (('p.rules::Rate', 'of'), None)
        """
        while root is not None and "::" not in root:
            if not rest:
                return None
            first, _, rest = rest.partition(".")
            root = self.member(root, first)
        return None if root is None else (root, rest)

    def exposed_submodules(self, module: str, seen: frozenset[str] = frozenset()) -> set[str]:
        """Return the submodules that ``from module import *`` binds, directly or through nested star imports.

        Examples:
            >>> scope = StarScope.build([{"name": "p", "status": "ok", "exports": ["rules", "Rate"]},
            ...     {"name": "p.rules", "status": "ok"}, {"name": "p.hidden", "status": "ok"}])
            >>> scope.exposed_submodules("p")
            {'p.rules'}
        """
        if module in seen:
            return set()
        entry = self.modules[module]
        exports = entry.get("exports")
        if exports is None:
            imported = (name.rpartition(".")[2] for name in entry.get("from_import_submodules", []))
            names = {name for name in imported if not name.startswith("_")}
        else:
            names = set(exports)
        targets = (self.member(module, name) for name in names)
        found = {target for target in targets if target is not None and "::" not in target}
        if exports is None:
            for base in self.providers(module):
                found |= self.exposed_submodules(base, seen | {module})
        return found

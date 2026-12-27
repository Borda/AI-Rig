"""Keep repository documentation links local and add homepage metadata.

Purpose: Build the site from the same Markdown that readers browse in the repository.

Scope: Product wrappers include one plugin README; links resolve beside that source, not beside the wrapper. Pages under
that plugin's docs/ folder publish beside the product page (``cc_foundry/skills.md`` for ``cc_foundry.md``); every other
reachable repository file is published under repository/.

Usage: MkDocs loads this module through the hooks setting in mkdocs.yml. The file collection hook discovers linked pages
before MkDocs validates or renders links.

Outputs: In-memory page content and additional MkDocs files, plus homepage JSON-LD. Source Markdown is never modified.
Existing product URLs remain unchanged.

Failure: Missing relative targets remain visible to MkDocs strict link validation; paths outside the checkout are never
added to the site. External URLs are retained.

Used by: Local MkDocs builds, the documentation CI workflow, and docs link regressions.
"""

import posixpath
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from xml.etree.ElementTree import Element

from markdown import Markdown
from markdown.extensions import Extension
from markdown.extensions.toc import slugify
from markdown.treeprocessors import Treeprocessor
from markdown_it import MarkdownIt
from mkdocs.config.defaults import MkDocsConfig
from mkdocs.structure.files import File, Files, InclusionLevel
from mkdocs.structure.pages import Page

#: Matches a snippet include line that embeds a plugin README and captures the README path.
_README_INCLUDE = re.compile(r'^--8<-- "(plugins/[^"\n]+/README\.md)"\s*$', re.MULTILINE)
_sources: dict[str, Path] = {}
_published: dict[Path, File] = {}
#: Plugin directory -> product page stem (``cc_foundry``), so ``<plugin>/docs/x.md`` publishes at ``<stem>/x.md``.
_plugin_pages: dict[Path, str] = {}
#: Page names a plugin ``docs/`` folder may not hold: they would take over the product page's own URL.
_RESERVED_DOC_NAMES = frozenset({"index.md", "README.md"})
#: Matches an explicit anchor line directly above an ATX heading and captures the anchor id and heading text.
_HEADING_ANCHOR = re.compile(r'^<a id="([^"]+)"></a>\n\n#{1,6} (.+)$', re.MULTILINE)


def _slugify(value: str, separator: str) -> str:
    """Slugify a heading, turning ``:`` into the separator so ``oss:release`` becomes ``oss-release``.

    Examples:
        >>> _slugify("/oss:release", "-")
        'oss-release'
        >>> _slugify("Example: code-review findings", "-")
        'example-code-review-findings'
    """
    return slugify(value.replace(":", separator), separator)


class _LocalLinks(Treeprocessor):
    """Translate parsed links without rewriting code samples or Markdown syntax."""

    def __init__(self, rewrite: Callable[[str], str]) -> None:
        """Bind the source-aware URL translator for one document."""
        super().__init__()
        self.rewrite = rewrite

    def run(self, root: Element) -> Element:
        """Rebase Markdown anchors and images before MkDocs validates their targets."""
        for element in root.iter():
            key = {"a": "href", "img": "src"}.get(element.tag)
            if key and element.get(key):
                element.set(key, self.rewrite(element.get(key)))
        return root


class _LinkExtension(Extension):
    """Install source-aware link translation ahead of MkDocs URL conversion."""

    def __init__(self, rewrite: Callable[[str], str]) -> None:
        """Retain the translator for this Markdown conversion."""
        super().__init__()
        self.rewrite = rewrite

    def extendMarkdown(self, md: Markdown) -> None:
        """Run after inline parsing and before MkDocs' priority-zero link handler."""
        md.treeprocessors.register(_LocalLinks(self.rewrite), "repository_links", 1)


def _docs_uri(target: Path) -> str | None:
    """Return the product-relative page URI for a file under a mapped plugin's ``docs/``, else ``None``.

    Examples:
        >>> _plugin_pages.clear()
        >>> _docs_uri(Path("/repo/plugins/x/docs/a.md")) is None
        True
        >>> _plugin_pages[Path("/repo/plugins/x")] = "product"
        >>> _docs_uri(Path("/repo/plugins/x/docs/sub/a.md"))
        'product/sub/a.md'
        >>> _docs_uri(Path("/repo/plugins/x/docs/index.md"))
        Traceback (most recent call last):
        ValueError: plugin docs may not hold index.md: /repo/plugins/x/docs/index.md
        >>> _plugin_pages.clear()
    """
    for plugin_dir, stem in _plugin_pages.items():
        docs = plugin_dir / "docs"
        if target.is_relative_to(docs):
            relative = target.relative_to(docs)
            if len(relative.parts) == 1 and relative.name in _RESERVED_DOC_NAMES:
                raise ValueError(f"plugin docs may not hold {relative.name}: {target}")
            return f"{stem}/{relative.as_posix()}"
    return None


def _rewrite_link(url: str, *, source: Path, page: File, files: Files, config: MkDocsConfig) -> str:
    """Publish a reachable local target and return its page-relative source URI."""
    parts = urlsplit(url)
    root = Path(config.config_file_path).resolve().parent
    repo_url = config.repo_url.rstrip("/")
    prefixes = (f"{repo_url}/blob/main/", f"{repo_url}/tree/main/")
    prefix = next((prefix for prefix in prefixes if url.startswith(prefix)), None)
    if prefix:
        target = root / unquote(urlsplit(url[len(prefix) :]).path)
    elif parts.scheme or parts.netloc or not parts.path or parts.path.startswith("/"):
        return url
    else:
        target = source.parent / unquote(parts.path)
    target = target.resolve()
    if target.is_dir():
        target = (target / "README.md").resolve()
    if not target.is_relative_to(root):
        return url
    if not target.is_file():
        return url
    if target not in _published:
        uri = _docs_uri(target) or "repository/" + target.relative_to(root).as_posix()
        added = File.generated(config, uri, abs_src_path=str(target), inclusion=InclusionLevel.NOT_IN_NAV)
        clash = next((file for file in files if file.dest_uri == added.dest_uri), None)
        if clash is not None:
            raise ValueError(f"{target} would publish at {added.dest_uri}, already taken by {clash.src_uri}")
        files.append(added)
        _sources[uri] = target
        _published[target] = added
    relative = posixpath.relpath(_published[target].src_uri, posixpath.dirname(page.src_uri) or ".")
    return urlunsplit(("", "", quote(relative, safe="/"), parts.query, parts.fragment))


def on_config(config: MkDocsConfig) -> MkDocsConfig:
    """Make generated heading ids and permalinks use ``-`` where the heading has a colon."""
    config.mdx_configs.setdefault("toc", {})["slugify"] = _slugify
    return config


def _legacy_anchor(match: re.Match[str]) -> str:
    """Keep the old colon-less id when a GitHub-style anchor now duplicates the generated heading id.

    The READMEs carry ``<a id="oss-release">`` so GitHub offers a readable anchor. MkDocs generates the same id from the
    heading, so the explicit anchor would be a duplicate; it is repointed to the old colon-less id so earlier links keep
    working, or dropped when both ids are equal.
    """
    anchor, heading = match[1], match[2].replace("`", "")
    if _slugify(heading, "-") != anchor:
        return match[0]
    legacy = slugify(heading, "-")
    head = match[0].split("\n\n", 1)[1]
    return head if legacy == anchor else f'<a id="{legacy}"></a>\n\n{head}'


def on_files(files: Files, config: MkDocsConfig) -> Files:
    """Expand product wrappers and collect the linked repository files before rendering."""
    _sources.clear()
    _published.clear()
    _plugin_pages.clear()
    root = Path(config.config_file_path).resolve().parent
    for file in files:
        source = Path(file.abs_src_path).resolve()
        _published[source] = file
        if file.is_documentation_page():
            content = file.content_string
            match = _README_INCLUDE.search(content)
            if match:
                source = (root / match[1]).resolve()
                if not source.is_relative_to(root):
                    raise ValueError(f"README include leaves the repository: {match[1]}")
                _plugin_pages[source.parent] = posixpath.splitext(file.src_uri)[0]
                file.content_string = (
                    content[: match.start()] + source.read_text(encoding="utf-8") + content[match.end() :]
                )
                # The content setter clears provenance; revision-date plugins
                # still need the actual README path for their Git lookup.
                file.abs_src_path = str(source)
        _sources[file.src_uri] = source
        _published[source] = file

    # Discover through the actual Markdown parser: reference links work, while
    # examples in fenced code do not accidentally become published files.
    visited: set[str] = set()
    while pending := [file for file in files.documentation_pages() if file.src_uri not in visited]:
        for file in pending:
            visited.add(file.src_uri)
            rewrite = partial(_rewrite_link, source=_sources[file.src_uri], page=file, files=files, config=config)
            extensions = [ext for ext in config.markdown_extensions if not isinstance(ext, _LinkExtension)]
            Markdown(extensions=[*extensions, _LinkExtension(rewrite)], extension_configs=config.mdx_configs).convert(
                file.content_string
            )
    return files


#: Back-link under the title of a docs page (``[📖 X README](../README.md)``). It helps on GitHub, where a file view
#: has no menu; the site's left menu already lists the plugin's Overview page, so the site drops it.
_BACK_LINK = re.compile(r"\A(# [^\n]*\n+)\[📖 [^\]\n]+\]\([^)\n]+\)[ \t]*\n+")


#: Opening tag of a collapsible block. GitHub renders Markdown inside it as written; MkDocs leaves the body as raw
#: text unless the tag carries ``markdown="1"`` (``md_in_html``), so the site adds that attribute.
_DETAILS_OPEN = re.compile(r"^<details(?![^>\n]*\bmarkdown=)([^>\n]*)>", re.MULTILINE)


#: List marker at the start of a list item's first line: indent, then ``-``/``*``/``+`` or an ordinal, then spaces.
_LIST_MARKER = re.compile(r"^ *(?:[-*+]|\d{1,9}[.)])(?: +|$)")
#: CommonMark parser, used only to find which lines belong to list items the way GitHub reads them.
_PARSER = MarkdownIt("commonmark").enable("table")
#: Tokens that only group list items; their lines are handled item by item.
_LIST_TOKENS = frozenset({"bullet_list_open", "ordered_list_open"})


def _indent_sublists(markdown: str) -> str:
    """Indent nested list content to at least four spaces per level.

    GitHub nests a sublist at the parent's text column (two or three spaces). Python-Markdown, which MkDocs uses, needs
    four spaces and otherwise renders the sublist flat. A CommonMark parse says which lines sit inside a list item, so
    fenced code, indented code and raw HTML outside lists are never touched. Spaces are only ever added, and each block
    moves as a whole, so literal indentation inside code is kept. Lists inside a blockquote are left as written.

    Examples:
        >>> print(_indent_sublists("- a\\n  - b\\n    - c"))
        - a
            - b
                - c
        >>> print(_indent_sublists("1. a\\n   more\\n   - b"))
        1. a
            more
            - b
        >>> print(_indent_sublists("```yaml\\n- a\\n  - b\\n```"))
        ```yaml
        - a
          - b
        ```
    """
    lines = markdown.split("\n")
    shifts = [0] * len(lines)
    items: list[tuple[int, int]] = []  # (first line, text column) of each open list item, outermost first
    quoted = 0

    def indent(number: int) -> int:
        return len(lines[number]) - len(lines[number].lstrip(" "))

    for token in _PARSER.parse(markdown):
        if token.type == "blockquote_close":
            quoted -= 1
        elif token.type == "list_item_close" and not quoted:
            items.pop()
        if token.map is None or token.type == "inline" or token.type in _LIST_TOKENS:
            continue
        start, end = token.map
        if not quoted and token.type == "list_item_open":
            marker = _LIST_MARKER.match(lines[start])
            if marker:
                shifts[start] = max(4 * len(items) - indent(start), 0)
                items.append((start, len(marker[0])))
            else:
                items.append((start, indent(start) + 2))
        elif not quoted and items:
            first, column = items[-1]
            on_marker_line = start == first
            current = column if on_marker_line else indent(start)
            step = 4 * len(items)
            shift = 0 if current >= step else step + max(current - column, 0) - current
            for number in range(start + on_marker_line, end):
                shifts[number] = shift
        if token.type == "blockquote_open":
            quoted += 1
    return "\n".join(" " * shift + line if line.strip() else line for line, shift in zip(lines, shifts))


def on_page_markdown(markdown: str, page: Page, config: MkDocsConfig, files: Files) -> str:
    """Resolve this page's links using the original repository source directory."""
    markdown = _BACK_LINK.sub(r"\1", markdown, count=1)
    markdown = _indent_sublists(markdown)
    markdown = _DETAILS_OPEN.sub(r'<details markdown="1"\1>', markdown)
    rewrite = partial(_rewrite_link, source=_sources[page.file.src_uri], page=page.file, files=files, config=config)
    config.markdown_extensions = [ext for ext in config.markdown_extensions if not isinstance(ext, _LinkExtension)]
    config.markdown_extensions.append(_LinkExtension(rewrite))
    return _HEADING_ANCHOR.sub(_legacy_anchor, markdown)


#: JSON-LD structured data block inserted before the closing head tag of generated pages.
_SCHEMA_JSON_LD = """\
<script type="application/ld+json">
  {
    "@context": "https://schema.org",
    "@graph": [
      {
        "@type": "Organization",
        "name": "AI-Rig by Borda",
        "url": "https://borda.github.io/AI-Rig/",
        "description": "Claude Code, Codex and OpenCode plugins for Python/ML OSS development.",
        "sameAs": ["https://github.com/Borda/AI-Rig"]
      },
      {
        "@type": "WebSite",
        "name": "Borda's AI-Rig",
        "url": "https://borda.github.io/AI-Rig/",
        "description": "Professional Claude Code and OpenAI Codex agent rig for Python/ML OSS development",
        "potentialAction": {
          "@type": "SearchAction",
          "target": {
            "@type": "EntryPoint",
            "urlTemplate": "https://borda.github.io/AI-Rig/search/?q={search_term_string}"
          },
          "query-input": "required name=search_term_string"
        }
      },
      {
        "@type": "SoftwareApplication",
        "name": "Borda's AI-Rig",
        "applicationCategory": "DeveloperApplication",
        "operatingSystem": "macOS, Linux, Windows",
        "description": "Six Claude Code plugins plus Codex Rig for Python/ML OSS development. Specialist roles, calibrated workflows, and validate-first discipline.",
        "url": "https://borda.github.io/AI-Rig/",
        "downloadUrl": "https://github.com/Borda/AI-Rig",
        "offers": {
          "@type": "Offer",
          "price": "0",
          "priceCurrency": "USD"
        },
        "author": {
          "@type": "Person",
          "name": "Jiri Borovec",
          "url": "https://github.com/Borda"
        },
        "featureList": [
          "16 specialist Claude Code agents across independently installable plugins",
          "Validate-first Python development with explicit reproduction and acceptance gates",
          "Evidence-backed issue, pull request, feedback-resolution, and release-readiness workflows",
          "Reviewable ML research planning, execution, verification, ablation, and retrospective workflows",
          "Static Python indexing, structural queries, test-impact analysis, and reference renames",
          "13 Codex workflows, one lifecycle manager, 15 role cards, and shared artifact gates",
          "Bidirectional Claude Code and Codex bridge for bounded implement, advise, and review calls",
          "GPU and TPU runs on Google Colab with approval before allocation and verified release"
        ],
        "hasPart": [
          {
            "@type": "SoftwareApplication",
            "name": "foundry",
            "description": "Claude configuration and workflow maintenance: 11 skills, 10 specialist agents, rules, hooks, audit, calibration, and reviewed instruction distillation.",
            "url": "https://borda.github.io/AI-Rig/cc_foundry/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "oss",
            "description": "Five OSS maintainer skills for analysis, PR review, feedback resolution, release-readiness assessment, and setup.",
            "url": "https://borda.github.io/AI-Rig/cc_oss/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "develop",
            "description": "Seven validate-first Python skills for planning, features, fixes, refactors, debugging, review, and setup.",
            "url": "https://borda.github.io/AI-Rig/cc_develop/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "research",
            "description": "Ten reviewable ML research skills for literature, planning, methodology review, bounded execution, verification, ablation, retrospectives, Kaggle, and setup.",
            "url": "https://borda.github.io/AI-Rig/cc_research/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "codemap-py",
            "description": "Six dual-runtime skills for static Python indexing, structural queries, test impact, reference renames, integration, and telemetry debriefs.",
            "url": "https://borda.github.io/AI-Rig/codemap-py/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "Codex Rig",
            "description": "Thirteen evidence-first Codex workflows, one legacy-shim lifecycle manager, fifteen role cards, shared gates, and reviewable artifacts.",
            "url": "https://borda.github.io/AI-Rig/codex-rig/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "bridge_CC-Codex",
            "description": "Bidirectional Claude Code and Codex bridge: bounded implement, advise, and review calls with explicit models, budgets, compact envelopes, and recursion safety.",
            "url": "https://borda.github.io/AI-Rig/bridge_cc-codex/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "colab-session",
            "description": "Two skills for Claude Code and Codex that run GPU and TPU work on Google Colab with approval before allocation and verified release.",
            "url": "https://borda.github.io/AI-Rig/colab-session/"
          },
          {
            "@type": "SoftwareApplication",
            "name": "jobs-runner",
            "description": "Three skills for Claude Code and Codex that run one bounded job on Modal, RunPod or Vast.ai and clean up with a price cap, approval and verified teardown.",
            "url": "https://borda.github.io/AI-Rig/jobs-runner/"
          }
        ]
      }
    ]
  }
</script>"""


def on_post_page(output, page, config):
    """Insert site metadata before the homepage's first closing head tag.

    Treat ``""``, ``"."``, and ``"./"`` as homepage URLs. Other pages and HTML
    without the literal ``</head>`` tag pass through unchanged. ``config`` is
    accepted for the MkDocs hook interface and is unused.

    Examples:
        >>> from types import SimpleNamespace
        >>> on_post_page("<head></head>", SimpleNamespace(url="guide/"), None)
        '<head></head>'
        >>> html = on_post_page("<head></head>", SimpleNamespace(url=""), None)
        >>> html.count('type="application/ld+json"')
        1
        >>> on_post_page("<body>Hello</body>", SimpleNamespace(url=""), None)
        '<body>Hello</body>'
    """
    if page.url in ("", ".", "./"):
        return output.replace("</head>", _SCHEMA_JSON_LD + "\n</head>", 1)
    return output

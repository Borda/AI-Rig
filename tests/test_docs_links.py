"""Check repository links after README content moves into the documentation site."""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from mkdocs.commands.build import build
from mkdocs.config import load_config

HOOKS = Path(__file__).resolve().parents[1] / "docs" / "hooks.py"


@pytest.fixture
def docs_project(tmp_path: Path) -> Path:
    """Write a scratch MkDocs project whose product page embeds a plugin README with nested guide links.

    Returns:
        Path of the ``mkdocs.yml`` that loads the repository's real ``docs/hooks.py`` link handling.
    """
    docs = tmp_path / "docs"
    plugin = tmp_path / "plugins" / "example"
    docs.mkdir()
    (plugin / "shared").mkdir(parents=True)
    (docs / "index.md").write_text("# Home\n\n[Product](product.md)\n", encoding="utf-8")
    (docs / "product.md").write_text('--8<-- "plugins/example/README.md"\n', encoding="utf-8")
    (plugin / "README.md").write_text(
        '# Product\n\n[Guide][guide]\n\n[guide]: shared/guide.md#details "Guide title"\n\n'
        "[Same guide](https://github.com/Borda/AI-Rig/blob/main/plugins/example/shared/guide.md#details)\n\n"
        "![Image](shared/picture.svg)\n\n[External](https://example.com/guide.md)\n\n"
        "```text\n[Example](not-a-real-file.md)\n```\n",
        encoding="utf-8",
    )
    (plugin / "shared" / "guide.md").write_text(
        "# Guide\n\n## Details\n\n[Back](../README.md)\n\n[Next](next.md)\n\n"
        "[Wrapper](../../../docs/product.md?view=full#product)\n",
        encoding="utf-8",
    )
    (plugin / "shared" / "next.md").write_text("# Next\n\n[Guide](guide.md)\n", encoding="utf-8")
    (plugin / "shared" / "picture.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    config_path = tmp_path / "mkdocs.yml"
    config_path.write_text(
        "site_name: Test\nsite_url: https://example.com/project/\n"
        "repo_url: https://github.com/Borda/AI-Rig\n"
        f"hooks: [{HOOKS.as_posix()}]\nplugins: []\nnav:\n  - Home: index.md\n  - Product: product.md\n",
        encoding="utf-8",
    )
    return config_path


@pytest.mark.integration
def test_included_readme_links_build_locally(docs_project: Path) -> None:
    """Keep nested guides, assets, reference links, and product links inside the site.

    A strict real MkDocs build embeds a README whose relative, reference-style and absolute repository links point at
    plugin files outside ``docs/``. The hook must publish those files under ``repository/`` and rewrite each link to
    them, while external links and fenced examples stay untouched.
    """
    site = docs_project.parent / "site"

    build(load_config(str(docs_project), strict=True))

    product = (site / "product" / "index.html").read_text(encoding="utf-8")
    guide = site / "repository" / "plugins" / "example" / "shared" / "guide" / "index.html"
    guide_html = guide.read_text(encoding="utf-8")
    assert product.count('href="../repository/plugins/example/shared/guide/#details"') == 2
    assert 'src="../repository/plugins/example/shared/picture.svg"' in product
    assert 'href="https://example.com/guide.md"' in product
    assert "[Example](not-a-real-file.md)" in product
    assert 'href="../../../../../product/"' in guide_html
    assert 'href="../../../../../product/?view=full#product"' in guide_html
    assert (guide.parent.parent / "next" / "index.html").exists()
    assert (guide.parent.parent / "picture.svg").exists()
    assert not (site / "repository" / "docs" / "product").exists()


def test_homepage_metadata_is_preserved() -> None:
    """Keep the existing JSON-LD injection while adding documentation link handling.

    The hook module serves two jobs; calling its page hook on a bare ``<head>`` must still inject exactly one JSON-LD
    block.
    """
    hooks = runpy.run_path(str(HOOKS))

    output = hooks["on_post_page"]("<head></head>", SimpleNamespace(url=""), None)

    assert output.count('type="application/ld+json"') == 1


@pytest.mark.integration
def test_colon_headings_get_hyphenated_ids_and_keep_legacy_anchor(tmp_path: Path) -> None:
    """Headings with a colon get hyphenated ids, and the old colon-less id keeps resolving.

    READMEs add ``<a id="oss-release">`` above ``### /oss:release`` so GitHub offers a readable anchor. MkDocs must
    generate the same hyphenated id for the heading, permalink and sidebar, without a duplicate id, and still serve the
    colon-less id older links used.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        '[Jump](#oss-release)\n\n<a id="oss-release"></a>\n\n### /oss:release\n\nBody.\n', encoding="utf-8"
    )
    config_path = tmp_path / "mkdocs.yml"
    config_path.write_text(
        "site_name: Test\nsite_url: https://example.com/project/\n"
        "repo_url: https://github.com/Borda/AI-Rig\n"
        f"hooks: [{HOOKS.as_posix()}]\nplugins: []\nmarkdown_extensions:\n  - toc:\n      permalink: true\n",
        encoding="utf-8",
    )

    build(load_config(str(config_path), strict=True))

    html = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert html.count('id="oss-release"') == 1
    assert 'href="#oss-release"' in html
    assert 'id="ossrelease"' in html


def _plugin_docs_project(tmp_path: Path, readme: str) -> Path:
    """Write a scratch MkDocs project whose ``product`` wrapper embeds ``plugins/example/README.md``.

    The wrapper and the plugin directory carry different names, so a test can tell which one names the published URL.

    Returns:
        Path of the ``mkdocs.yml`` that loads the repository's real ``docs/hooks.py``.
    """
    docs = tmp_path / "docs"
    plugin = tmp_path / "plugins" / "example"
    (plugin / "docs").mkdir(parents=True)
    (plugin / "assets").mkdir()
    docs.mkdir()
    (docs / "index.md").write_text("# Home\n\n[Product](product.md)\n", encoding="utf-8")
    (docs / "product.md").write_text('--8<-- "plugins/example/README.md"\n', encoding="utf-8")
    (plugin / "README.md").write_text(readme, encoding="utf-8")
    (plugin / "docs" / "guide.md").write_text(
        "# Guide\n\n[Back](../README.md#top)\n\n## Details\n\n![Pic](../assets/picture.svg)\n\n[Other](other.md#more)\n",
        encoding="utf-8",
    )
    (plugin / "docs" / "other.md").write_text("# Other\n\n## More\n\n[Details](guide.md#details)\n", encoding="utf-8")
    (plugin / "assets" / "picture.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    config_path = tmp_path / "mkdocs.yml"
    config_path.write_text(
        "site_name: Test\nsite_url: https://example.com/project/\n"
        "repo_url: https://github.com/Borda/AI-Rig\n"
        f"hooks: [{HOOKS.as_posix()}]\nplugins: []\n"
        "nav:\n  - Home: index.md\n  - Product:\n      - Overview: product.md\n      - Guide: product/guide.md\n",
        encoding="utf-8",
    )
    return config_path


@pytest.mark.integration
def test_plugin_docs_publish_beside_the_product_page(tmp_path: Path) -> None:
    """Publish pages under a plugin's ``docs/`` at the wrapper's URL, and everything else under ``repository/``.

    The product URL stays the wrapper's, detail pages follow it (``product/guide/``, not ``example/guide/``), a back
    link to the README returns to the product page, and a plugin file outside ``docs/`` keeps the ``repository/`` home.
    """
    config_path = _plugin_docs_project(
        tmp_path, '# Product\n\n<a id="top"></a>\n\n[Guide](docs/guide.md#details)\n\n![Pic](assets/picture.svg)\n'
    )

    build(load_config(str(config_path), strict=True))

    site = tmp_path / "site"
    product = (site / "product" / "index.html").read_text(encoding="utf-8")
    guide = (site / "product" / "guide" / "index.html").read_text(encoding="utf-8")
    assert 'href="guide/#details"' in product
    assert 'src="../repository/plugins/example/assets/picture.svg"' in product
    assert 'href="../#top"' in guide
    assert 'href="../other/#more"' in guide
    assert (site / "product" / "other" / "index.html").exists()
    assert not (site / "example").exists()


@pytest.mark.integration
def test_plugin_docs_refuse_a_page_that_overwrites_a_site_page(tmp_path: Path) -> None:
    """Fail the build when a plugin docs page would publish at the URL of a page the site already owns."""
    config_path = _plugin_docs_project(tmp_path, "# Product\n\n[Guide](docs/guide.md)\n")
    (tmp_path / "docs" / "product").mkdir()
    (tmp_path / "docs" / "product" / "guide.md").write_text("# Native guide\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"product/guide/index\.html"):
        build(load_config(str(config_path), strict=True))


@pytest.mark.integration
def test_plugin_docs_refuse_a_page_that_takes_over_the_product_url(tmp_path: Path) -> None:
    """Fail the build when a plugin's ``docs/`` links an ``index.md``, which would shadow the product page."""
    config_path = _plugin_docs_project(tmp_path, "# Product\n\n[Index](docs/index.md)\n")
    (tmp_path / "plugins" / "example" / "docs" / "index.md").write_text("# Index\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"index\.md"):
        build(load_config(str(config_path), strict=True))


@pytest.mark.integration
def test_two_space_sublists_stay_nested_on_the_site(docs_project: Path) -> None:
    """Keep GitHub-style sublists nested on the site.

    The repository Markdown indents a sublist by two spaces under ``-`` and three under ``1.``, which GitHub nests but
    Python-Markdown renders flat unless the hook re-indents it.
    """
    readme = docs_project.parent / "plugins" / "example" / "README.md"
    readme.write_text("# Product\n\n- parent\n  - child\n\nThen:\n\n1. step\n   - detail\n", encoding="utf-8")
    site = docs_project.parent / "site"

    build(load_config(str(docs_project), strict=True))

    product = (site / "product" / "index.html").read_text(encoding="utf-8")
    flat = product.replace("\n", "")
    assert "<li>parent<ul><li>child</li></ul></li>" in flat
    assert "<li>step<ul><li>detail</li></ul></li>" in flat


@pytest.mark.parametrize(
    "markdown_text",
    [
        pytest.param("Text:\n\n        - literal\n          - kept", id="indented-code"),
        pytest.param("```yaml\n- a\n  - b\n```", id="fenced-code"),
        pytest.param("<pre>\n- a\n  - b\n</pre>", id="raw-html"),
        pytest.param("> - a\n>   - b", id="blockquote"),
        pytest.param("Intro\n\n| a |\n| - |\n| 1 |", id="table"),
    ],
)
def test_sublist_indent_leaves_non_list_text_alone(markdown_text: str) -> None:
    """Never re-indent content that is not a list, so code samples keep their literal spacing."""
    hooks = runpy.run_path(str(HOOKS))

    assert hooks["_indent_sublists"](markdown_text) == markdown_text


@pytest.mark.parametrize(
    ("markdown_text", "expected"),
    [
        pytest.param(
            "- ```text\n  x\n  ```\n\n## Next\n\n- a\n  - b",
            "- ```text\n    x\n    ```\n\n## Next\n\n- a\n    - b",
            id="fence-on-marker-line",
        ),
        pytest.param("- a\n\n## Next\n\n  - b", "- a\n\n## Next\n\n  - b", id="state-ends-at-heading"),
    ],
)
def test_sublist_indent_tracks_list_boundaries(markdown_text: str, expected: str) -> None:
    """Close list state where GitHub closes it, so later blocks do not move into an earlier item."""
    hooks = runpy.run_path(str(HOOKS))

    assert hooks["_indent_sublists"](markdown_text) == expected

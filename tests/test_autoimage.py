from __future__ import annotations

import logging
import subprocess
import sys
from base64 import b64decode
from html.parser import HTMLParser
from importlib.metadata import version as package_version
from pathlib import Path
from types import SimpleNamespace

import pytest
from docutils import nodes
from docutils.parsers.rst.directives.images import Image

from sphinx_autoimage.main import (
    AUTOIMAGE_NODE_FLAG,
    AUTOIMAGE_SCALE_FOR,
    PACKAGE_NAME,
    AutoimageConfigError,
    _add_auto_height,
    find_image,
    get_config_autoimage_scales,
    get_extension_version,
    parse_scale_for,
    resolve_autoimages,
)


class DummyEnv:
    def __init__(self, srcdir: Path, *, docname: str = "index") -> None:
        self.srcdir = srcdir
        self.docname = docname
        self.config = SimpleNamespace(autoimage_sources=["."])
        self.app = SimpleNamespace(srcdir=srcdir)

    def doc2path(self, docname: str, base: bool = True) -> str:
        assert base is True
        return str(self.srcdir / f"{docname}.rst")


def make_app(
    *,
    builder_name: str,
    builder_format: str | None = None,
    autoimage_scales: dict[str, int | str | None] | None = None,
    autoimage_warn_on_scale_fallback: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        builder=SimpleNamespace(name=builder_name, format=builder_format),
        config=SimpleNamespace(
            autoimage_scales=autoimage_scales or {},
            autoimage_warn_on_scale_fallback=autoimage_warn_on_scale_fallback,
        ),
    )


def make_doctree(image: nodes.image) -> nodes.document:
    doctree = nodes.document("", "")
    doctree += image
    return doctree


def test_extension_version_comes_from_package_metadata() -> None:
    assert get_extension_version() == package_version(PACKAGE_NAME)


def test_parse_scale_for_accepts_percent_pairs() -> None:
    assert parse_scale_for("html=100, latex=70%, my-builder=85") == {
        "html": 100,
        "latex": 70,
        "my-builder": 85,
    }


def test_parse_scale_for_rejects_invalid_items() -> None:
    with pytest.raises(ValueError, match="builder=percentage"):
        parse_scale_for("html=100, latex")


def test_resolve_autoimages_prefers_local_builder_name() -> None:
    image = nodes.image(uri="diagram.png")
    image[AUTOIMAGE_NODE_FLAG] = True
    image[AUTOIMAGE_SCALE_FOR] = {"html": 100, "latex": 70}

    resolve_autoimages(make_app(builder_name="latex", builder_format="latex"), make_doctree(image), "index")

    assert image["scale"] == 70


def test_resolve_autoimages_uses_builder_format_fallback() -> None:
    image = nodes.image(uri="diagram.png")
    image[AUTOIMAGE_NODE_FLAG] = True
    image[AUTOIMAGE_SCALE_FOR] = {}

    app = make_app(
        builder_name="dirhtml",
        builder_format="html",
        autoimage_scales={"html": "90", "*": 50},
    )

    resolve_autoimages(app, make_doctree(image), "index")

    assert image["scale"] == 90


def test_resolve_autoimages_warns_when_generic_scale_fallback_is_used(caplog: pytest.LogCaptureFixture) -> None:
    image = nodes.image(uri="diagram.png")
    image[AUTOIMAGE_NODE_FLAG] = True
    image[AUTOIMAGE_SCALE_FOR] = {}

    app = make_app(
        builder_name="custom",
        builder_format="custom-format",
        autoimage_scales={"*": 50},
    )

    with caplog.at_level(logging.WARNING, logger="sphinx_autoimage.main"):
        resolve_autoimages(app, make_doctree(image), "index")

    assert image["scale"] == 50
    assert "using autoimage_scales['*'] fallback" in caplog.text
    assert "builder 'custom'" in caplog.text


def test_resolve_autoimages_can_disable_generic_scale_fallback_warning(caplog: pytest.LogCaptureFixture) -> None:
    image = nodes.image(uri="diagram.png")
    image[AUTOIMAGE_NODE_FLAG] = True
    image[AUTOIMAGE_SCALE_FOR] = {}

    app = make_app(
        builder_name="custom",
        autoimage_scales={"*": 50},
        autoimage_warn_on_scale_fallback=False,
    )

    with caplog.at_level(logging.WARNING, logger="sphinx_autoimage.main"):
        resolve_autoimages(app, make_doctree(image), "index")

    assert image["scale"] == 50
    assert "using autoimage_scales['*'] fallback" not in caplog.text


def test_resolve_autoimages_emits_generic_scale_fallback_warning_once(caplog: pytest.LogCaptureFixture) -> None:
    first_image = nodes.image(uri="first.png")
    first_image[AUTOIMAGE_NODE_FLAG] = True
    first_image[AUTOIMAGE_SCALE_FOR] = {}
    second_image = nodes.image(uri="second.png")
    second_image[AUTOIMAGE_NODE_FLAG] = True
    second_image[AUTOIMAGE_SCALE_FOR] = {}

    app = make_app(builder_name="custom", autoimage_scales={"*": 50})

    with caplog.at_level(logging.WARNING, logger="sphinx_autoimage.main"):
        resolve_autoimages(app, make_doctree(first_image), "index")
        resolve_autoimages(app, make_doctree(second_image), "chapter")

    assert caplog.text.count("using autoimage_scales['*'] fallback") == 1


def test_resolve_autoimages_keeps_plain_image_nodes_untouched() -> None:
    image = nodes.image(uri="diagram.png")

    resolve_autoimages(
        make_app(builder_name="html", builder_format="html", autoimage_scales={"html": 80}),
        make_doctree(image),
        "index",
    )

    assert "scale" not in image


def test_config_scale_map_accepts_custom_builders() -> None:
    app = make_app(builder_name="custom", autoimage_scales={"custom": "85%", "*": None})

    scales = get_config_autoimage_scales(app)

    assert scales["custom"] == 85
    assert scales["*"] is None
    assert "html" in scales


def test_config_scale_map_rejects_invalid_scale() -> None:
    app = make_app(builder_name="html", autoimage_scales={"html": "large"})

    with pytest.raises(AutoimageConfigError):
        get_config_autoimage_scales(app)


def test_find_image_resolves_configured_source_relative_to_document(tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    (image_dir / "diagram.png").write_bytes(b"not-a-real-png")
    (tmp_path / "docs").mkdir()

    env = DummyEnv(tmp_path / "docs")
    env.config.autoimage_sources = [image_dir]

    assert find_image("diagram.png", env) == "../images/diagram.png"


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("width: 300px; height: 200px;", "width: 300px; height: 200px; height: auto;"),
        ("min-height: auto", "min-height: auto; height: auto;"),
        ("width: 300px; height: auto;", "width: 300px; height: auto;"),
        ("HEIGHT : AUTO !important", "HEIGHT : AUTO !important"),
    ],
)
def test_add_auto_height_preserves_attributes_and_existing_style(style: str, expected: str) -> None:
    attributes = {"width": "300", "height": "200", "style": style}

    _add_auto_height(attributes)

    assert attributes == {"width": "300", "height": "200", "style": expected}


class HTMLTags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: dict[str, list[dict[str, str | None]]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.setdefault(tag, []).append(dict(attrs))


@pytest.mark.parametrize(
    ("builder", "auto_height", "configured_margin", "expected_margin"),
    [
        ("html", True, None, "0"),
        ("html", False, 8, "8px"),
        ("singlehtml", True, "0 auto", "0 auto"),
    ],
)
def test_html_image_styles(
    tmp_path: Path, builder: str, auto_height: bool, configured_margin: str | int | None, expected_margin: str
) -> None:
    srcdir = tmp_path / "source"
    srcdir.mkdir()
    conf = r"""from sphinx.writers.html5 import HTML5Translator

extensions = ['sphinx_autoimage']

class ProjectHTMLTranslator(HTML5Translator):
    def starttag(self, node, tagname, suffix="\n", **attributes):
        if tagname == "img":
            attributes["data-project-translator"] = "active"
        return super().starttag(node, tagname, suffix, **attributes)

def setup(app):
    for builder in ("html", "singlehtml"):
        app.set_translator(builder, ProjectHTMLTranslator)
"""
    if not auto_height:
        conf += "autoimage_auto_height = False\n"
    if configured_margin is not None:
        conf += f"autoimage_figure_margin = {configured_margin!r}\n"
    (srcdir / "conf.py").write_text(conf, encoding="utf-8")
    svg_path = srcdir / "diagram.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"/>',
        encoding="utf-8",
    )
    (srcdir / "diagram.png").write_bytes(
        b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2cAAAAASUVORK5CYII=")
    )
    index = """Autoimage test
==============

.. autoimage:: diagram.png
   :alt: Scaled image
   :width: 200px
   :height: 100px
   :scale-for: html=50
   :class: custom-image

.. autofigure:: diagram.svg
   :alt: Scaled figure image
   :scale: 50
   :class: custom-figure-image
   :figclass: custom-figure
   :target: https://example.com/

   Figure caption.

   .. image:: diagram.svg
      :alt: Plain legend image
      :height: 100px

.. autofigure:: diagram.svg
   :alt: Figure with margin override
   :margin: 1rem auto 0 -2px
   :figwidth: 80%

   Figure with an explicit margin.

.. figure:: diagram.svg
   :alt: Plain figure
   :figclass: plain-figure

   Plain figure.

.. autoimage:: diagram.svg
   :alt: Unscaled image with dimensions
   :width: 200
   :height: 100

.. autoimage:: diagram.svg
   :alt: Builder without matching scale
   :scale-for: latex=50
"""
    if "loading" in Image.option_spec:
        index += f"""
.. autofigure:: {svg_path.as_uri()}
   :alt: Embedded SVG
   :loading: embed
   :width: 200
   :height: 100
   :scale: 50
   :margin: 12px
"""
    (srcdir / "index.rst").write_text(index, encoding="utf-8")

    outdir = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, "-m", "sphinx", "-b", builder, "-q", "-W", str(srcdir), str(outdir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    html = HTMLTags()
    html.feed((outdir / "index.html").read_text(encoding="utf-8"))
    images = {tag["alt"]: tag for tag in html.tags["img"]}
    default_figure, overridden_figure, plain_figure, *other_figures = html.tags["figure"]
    figure_classes = (default_figure["class"] or "").split()
    assert {"sphinx-autoimage", "custom-figure"} <= set(figure_classes)
    assert _inline_declarations(default_figure)["margin"] == expected_margin
    assert _inline_declarations(overridden_figure) == {"width": "80%", "margin": "1rem auto 0 -2px"}
    assert "plain-figure" in (plain_figure["class"] or "").split()
    assert "margin" not in _inline_declarations(plain_figure)
    assert all("margin" not in _inline_declarations(image) for image in images.values())

    for alt, custom_class in [("Scaled image", "custom-image"), ("Scaled figure image", "custom-figure-image")]:
        image = images[alt]
        classes = (image["class"] or "").split()
        assert {"sphinx-autoimage", custom_class} <= set(classes)
        assert image["data-project-translator"] == "active"
        declarations = _inline_declarations(image)
        if alt == "Scaled image":
            assert "width" not in image
            assert float(declarations["width"].removesuffix("px")) == 100
        else:
            assert image["width"] == "100"
            assert image["height"] == "50"
        if auto_height:
            assert declarations["height"] == "auto"
            if alt == "Scaled image":
                assert "height: 50px;" in (image.get("style") or "") or "height: 50.0px;" in (image.get("style") or "")
        else:
            height = declarations.get("height", image.get("height") or "")
            assert float(height.removesuffix("px")) == 50
        assert "max-width" not in declarations

    with_dimensions = images["Unscaled image with dimensions"]
    assert with_dimensions["width"] == "200"
    assert with_dimensions["height"] == "100"
    without_scale = images["Builder without matching scale"]
    assert "width" not in without_scale
    assert "height" not in without_scale
    for image in [with_dimensions, without_scale]:
        assert "sphinx-autoimage" in (image["class"] or "").split()
        assert _inline_declarations(image) == ({"height": "auto"} if auto_height else {})

    plain = images["Plain legend image"]
    assert "sphinx-autoimage" not in (plain.get("class") or "").split()
    height = _inline_declarations(plain).get("height", plain.get("height") or "")
    assert float(height.removesuffix("px")) == 100

    if "loading" in Image.option_spec:
        (embedded_figure,) = other_figures
        assert _inline_declarations(embedded_figure)["margin"] == "12px"
        svg = next(tag for tag in html.tags["svg"] if "sphinx-autoimage" in (tag.get("class") or "").split())
        assert svg["width"] == "100"
        assert svg["height"] == "50"
        assert _inline_declarations(svg) == ({"height": "auto"} if auto_height else {})

    assert all("sphinx-autoimage.css" not in (tag.get("href") or "") for tag in html.tags["link"])


def _inline_declarations(tag: dict[str, str | None]) -> dict[str, str]:
    return {
        key.strip(): value.strip()
        for declaration in (tag.get("style") or "").split(";")
        if declaration.strip()
        for key, value in [declaration.split(":", 1)]
    }

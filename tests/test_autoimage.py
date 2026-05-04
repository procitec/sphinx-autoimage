from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from docutils import nodes

from sphinx_autoimage.main import (
    AUTOIMAGE_NODE_FLAG,
    AUTOIMAGE_SCALE_FOR,
    AutoimageConfigError,
    find_image,
    get_config_autoimage_scales,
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
) -> SimpleNamespace:
    return SimpleNamespace(
        builder=SimpleNamespace(name=builder_name, format=builder_format),
        config=SimpleNamespace(autoimage_scales=autoimage_scales or {}),
    )


def make_doctree(image: nodes.image) -> nodes.document:
    doctree = nodes.document("", "")
    doctree += image
    return doctree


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

from __future__ import annotations

import logging
from importlib.metadata import version as package_version
from pathlib import Path
from types import SimpleNamespace

import pytest
from docutils import nodes

from sphinx_autoimage.main import (
    AUTOIMAGE_NODE_FLAG,
    AUTOIMAGE_SCALE_FOR,
    PACKAGE_NAME,
    AutoimageConfigError,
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

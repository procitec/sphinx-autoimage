from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from docutils import nodes
from docutils.parsers.rst import directives
from docutils.parsers.rst.directives.images import Image
from sphinx.application import Sphinx
from sphinx.directives.patches import Figure
from sphinx.environment import BuildEnvironment
from sphinx.errors import SphinxError
from sphinx.util import logging

logger = logging.getLogger(__name__)

PACKAGE_NAME = "sphinx-autoimage"


def get_extension_version() -> str:
    """Return the installed package version from package metadata.

    The version is maintained in ``pyproject.toml`` only. When the package is
    installed, that value is exposed through Python package metadata and used
    by Sphinx in ``setup()``. The fallback is only for direct source-tree usage
    without an installed distribution.
    """
    try:
        return package_version(PACKAGE_NAME)
    except PackageNotFoundError:
        return "0+unknown"


# Builder names that were hard-coded by the legacy extension. They stay available
# as deprecated directive options and as built-in keys in the configuration map.
BASE_BUILDER_SCALES: dict[str, int | None] = {
    "html": None,
    "singlehtml": None,
    "latex": None,
    "simplepdf": None,
    "qthelp": None,
    "epub2": None,
    "mobi": None,
}

LEGACY_SCALE_OPTIONS = tuple(f"scale-{builder}" for builder in BASE_BUILDER_SCALES)

AUTOIMAGE_NODE_FLAG = "autoimage"
AUTOIMAGE_ORIGINAL_URI = "autoimage_original_uri"
AUTOIMAGE_SCALE_FOR = "autoimage_scale_for"
AUTOFIGURE_MARGIN = "autofigure_margin"

AUTOIMAGE_CSS_CLASS = "sphinx-autoimage"

_FALLBACK_SCALE_WARNING_KEY = "_autoimage_warned_fallback_scale_builders"

_REMOTE_SCHEMES = {"http", "https", "ftp", "mailto", "data"}
_SCALE_FOR_SPLIT_RE = re.compile(r"\s*,\s*")


class AutoimageConfigError(SphinxError):
    category = "autoimage configuration error"


def _parse_percentage(value: Any, *, context: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value

    text = str(value).strip()
    match = re.fullmatch(r"([0-9]+)\s*%?", text)
    if match:
        return int(match.group(1))

    try:
        return directives.percentage(text)
    except Exception as exc:  # noqa: BLE001 - normalize docutils parser errors.
        raise ValueError(f"invalid percentage for {context}: {value!r}") from exc


def parse_scale_for(value: str) -> dict[str, int]:
    """Parse ``builder=percent`` pairs from the ``:scale-for:`` option.

    Example::

        :scale-for: html=100, latex=70, mybuilder=80
    """
    result: dict[str, int] = {}
    value = value.strip()
    if not value:
        return result

    for item in _SCALE_FOR_SPLIT_RE.split(value):
        builder, separator, raw_scale = item.partition("=")
        builder = builder.strip()
        raw_scale = raw_scale.strip()

        if not separator or not builder or not raw_scale:
            raise ValueError(
                f"expected comma-separated builder=percentage pairs, for example 'html=100, latex=70'; got {item!r}"
            )

        result[builder] = _parse_percentage(raw_scale, context=f"scale-for[{builder!r}]")

    return result


def _coerce_scale(value: Any, *, context: str) -> int | None:
    if value is None:
        return None

    try:
        return _parse_percentage(value, context=context)
    except ValueError as exc:
        raise AutoimageConfigError(str(exc)) from exc


def _normalize_scale_map(raw: Mapping[str, Any], *, context: str) -> dict[str, int | None]:
    normalized: dict[str, int | None] = {}

    for builder, scale in raw.items():
        if not isinstance(builder, str) or not builder.strip():
            raise AutoimageConfigError(
                f"invalid builder key in {context}; expected a non-empty string, got {builder!r}"
            )
        normalized[builder.strip()] = _coerce_scale(scale, context=f"{context}[{builder!r}]")

    return normalized


def get_config_autoimage_scales(app: Sphinx) -> dict[str, int | None]:
    """Return base builder scales merged with ``conf.py`` overrides."""
    configured = getattr(app.config, "autoimage_scales", {}) or {}
    if not isinstance(configured, Mapping):
        raise AutoimageConfigError(
            "invalid configuration for autoimage_scales. Expected a mapping like {'html': 100, 'latex': 70, '*': 100}."
        )

    return {
        **BASE_BUILDER_SCALES,
        **_normalize_scale_map(configured, context="autoimage_scales"),
    }


def _as_sequence(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        return [value]
    if isinstance(value, Sequence):
        return list(value)
    raise AutoimageConfigError(
        "invalid configuration for autoimage_sources. Expected a path string, pathlib.Path, or a sequence of paths."
    )


def get_config_autoimage_sources(env: BuildEnvironment) -> list[Path]:
    """Return configured image source directories as absolute paths."""
    configured = getattr(env.config, "autoimage_sources", ".")
    raw_sources = _as_sequence(configured)

    if not raw_sources:
        raw_sources = ["."]

    srcdir = Path(getattr(env, "srcdir", env.app.srcdir)).resolve()
    sources: list[Path] = []

    for raw_source in raw_sources:
        if not isinstance(raw_source, (str, os.PathLike)):
            raise AutoimageConfigError(
                f"invalid entry in autoimage_sources. Expected path-like entries, got {raw_source!r}."
            )

        source = Path(raw_source)
        if not source.is_absolute():
            source = srcdir / source
        sources.append(source.resolve())

    return sources


def _is_remote_uri(uri: str) -> bool:
    parsed = urlparse(uri)
    return parsed.scheme in _REMOTE_SCHEMES


def _doc_source_dir(env: BuildEnvironment, docname: str | None = None) -> Path:
    docname = docname or getattr(env, "docname", None)
    if not docname:
        return Path(getattr(env, "srcdir", env.app.srcdir)).resolve()

    try:
        path = env.doc2path(docname, base=True)
    except TypeError:
        path = env.doc2path(docname)

    return Path(path).resolve().parent


def _to_doc_relative_uri(path: Path, *, env: BuildEnvironment, docname: str | None = None) -> str:
    doc_dir = _doc_source_dir(env, docname)
    relative = os.path.relpath(path.resolve(), start=doc_dir)
    return Path(relative).as_posix()


def find_image(filename: str, env: BuildEnvironment, docname: str | None = None) -> str:
    """Find ``filename`` below ``autoimage_sources`` and return a Sphinx URI.

    The returned path is relative to the current source document, because the
    standard image/figure directives expect a source-relative URI.
    """
    if _is_remote_uri(filename) or Path(filename).is_absolute():
        return filename

    for source_root in get_config_autoimage_sources(env):
        candidate = (source_root / filename).resolve()
        if candidate.exists():
            return _to_doc_relative_uri(candidate, env=env, docname=docname)

    return filename


def _builder_format(app: Sphinx) -> str | None:
    value = getattr(app.builder, "format", None)
    return value if isinstance(value, str) and value else None


def _strip_autoimage_options(options: dict[str, Any]) -> tuple[dict[str, int], dict[str, Any]]:
    """Remove autoimage-only options before delegating to docutils/Sphinx.

    Legacy ``scale-<builder>`` options are loaded first. The newer ``scale-for``
    map is then merged on top, so it wins if both syntaxes specify the same
    builder.
    """
    scale_for: dict[str, int] = {}

    for option_name in LEGACY_SCALE_OPTIONS:
        if option_name in options:
            builder = option_name.removeprefix("scale-")
            scale_for[builder] = options.pop(option_name)

    scale_for.update(options.pop("scale-for", {}) or {})

    return scale_for, options


def _mark_autoimage_nodes(
    result: Sequence[nodes.Node],
    *,
    original_uri: str,
    scale_for: Mapping[str, int],
    figure_margin: str | None = None,
) -> None:
    for node in result:
        # A figure's first child is its image, optionally wrapped in a link.
        if isinstance(node, nodes.figure):
            _add_css_class(node, AUTOIMAGE_CSS_CLASS)
            node[AUTOFIGURE_MARGIN] = figure_margin
            node = node[0]
        if isinstance(node, nodes.reference):
            node = node[0]
        if isinstance(node, nodes.image):
            _add_css_class(node, AUTOIMAGE_CSS_CLASS)
            node[AUTOIMAGE_NODE_FLAG] = True
            node[AUTOIMAGE_ORIGINAL_URI] = original_uri
            node[AUTOIMAGE_SCALE_FOR] = dict(scale_for)


def _add_css_class(node: nodes.Element, css_class: str) -> None:
    if css_class not in node["classes"]:
        node["classes"].append(css_class)


def _apply_default_align(options: dict[str, Any], env: BuildEnvironment) -> None:
    default_align = getattr(env.config, "autoimage_default_align", "center")
    if default_align and "align" not in options:
        options["align"] = default_align


class Autoimage(Image):
    """Image directive with config-driven builder-aware scaling."""

    option_spec = Image.option_spec.copy()
    option_spec.update({"scale-for": parse_scale_for})
    option_spec.update({name: directives.percentage for name in LEGACY_SCALE_OPTIONS})

    def run(self) -> list[nodes.Node]:
        env: BuildEnvironment = self.state.document.settings.env
        original_uri = self.arguments[0]

        # Image discovery is builder-neutral and can therefore stay in the read phase.
        self.arguments[0] = find_image(original_uri, env)

        original_options = self.options
        options = dict(self.options)
        scale_for, options = _strip_autoimage_options(options)
        _apply_default_align(options, env)

        self.options = options
        try:
            result = super().run()
        finally:
            self.options = original_options
            self.arguments[0] = original_uri

        _mark_autoimage_nodes(result, original_uri=original_uri, scale_for=scale_for)
        return result


def _parse_figure_margin(value: str) -> str:
    value = directives.unchanged_required(value).strip()
    if not value or any(token in value for token in (";", "{", "}", "/*", "*/")):
        raise ValueError(f"expected a CSS margin value, got {value!r}")
    return value


class Autofigure(Figure):
    """Figure directive with config-driven builder-aware image scaling."""

    option_spec = Figure.option_spec.copy()
    option_spec.update({"scale-for": parse_scale_for, "margin": _parse_figure_margin})
    option_spec.update({name: directives.percentage for name in LEGACY_SCALE_OPTIONS})

    def run(self) -> list[nodes.Node]:
        env: BuildEnvironment = self.state.document.settings.env
        original_uri = self.arguments[0]

        # Figure delegates image creation internally; resolve the URI before delegation.
        self.arguments[0] = find_image(original_uri, env)

        original_options = self.options
        options = dict(self.options)
        margin = options.pop("margin", None)
        scale_for, options = _strip_autoimage_options(options)
        _apply_default_align(options, env)

        self.options = options
        try:
            result = super().run()
        finally:
            self.options = original_options
            self.arguments[0] = original_uri

        _mark_autoimage_nodes(result, original_uri=original_uri, scale_for=scale_for, figure_margin=margin)
        return result


def _select_scale(
    *,
    local_scales: Mapping[str, int],
    explicit_scale: int | None,
    configured_scales: Mapping[str, int | None],
    builder_name: str,
    builder_format: str | None,
) -> tuple[int | None, bool]:
    """Return the selected scale and whether the generic fallback was used."""
    candidates: list[int | None] = [local_scales.get(builder_name)]

    if builder_format:
        candidates.append(local_scales.get(builder_format))

    candidates.extend([explicit_scale, configured_scales.get(builder_name)])

    if builder_format:
        candidates.append(configured_scales.get(builder_format))

    for candidate in candidates:
        if candidate is not None:
            return candidate, False

    fallback_scale = configured_scales.get("*")
    if fallback_scale is not None:
        return fallback_scale, True

    return None, False


def _warn_scale_fallback_once(app: Sphinx, *, builder_name: str, builder_format: str | None, docname: str) -> None:
    if not getattr(app.config, "autoimage_warn_on_scale_fallback", True):
        return

    warned_builders = getattr(app, _FALLBACK_SCALE_WARNING_KEY, None)
    if warned_builders is None:
        warned_builders = set()
        setattr(app, _FALLBACK_SCALE_WARNING_KEY, warned_builders)

    warning_key = (builder_name, builder_format)
    if warning_key in warned_builders:
        return

    warned_builders.add(warning_key)

    if builder_format:
        builder_description = f"builder {builder_name!r} with format {builder_format!r}"
    else:
        builder_description = f"builder {builder_name!r}"

    logger.warning(
        "autoimage: using autoimage_scales['*'] fallback for %s while resolving %s; "
        "add a specific autoimage_scales entry or set autoimage_warn_on_scale_fallback = False to disable this warning",
        builder_description,
        docname,
        type="autoimage",
        subtype="scale-fallback",
    )


def resolve_autoimages(app: Sphinx, doctree: nodes.document, docname: str) -> None:
    """Apply builder-specific values shortly before writing output.

    This avoids storing builder-specific scale values in the cached environment.
    """
    builder_name = app.builder.name
    builder_format = _builder_format(app)
    configured_scales = get_config_autoimage_scales(app)

    for image in doctree.findall(nodes.image):
        if not image.get(AUTOIMAGE_NODE_FLAG):
            continue

        local_scales = image.get(AUTOIMAGE_SCALE_FOR, {}) or {}
        if not isinstance(local_scales, Mapping):
            local_scales = {}

        selected_scale, used_fallback = _select_scale(
            local_scales=local_scales,
            explicit_scale=image.get("scale"),
            configured_scales=configured_scales,
            builder_name=builder_name,
            builder_format=builder_format,
        )

        if selected_scale is not None:
            image["scale"] = selected_scale

        if used_fallback:
            _warn_scale_fallback_once(app, builder_name=builder_name, builder_format=builder_format, docname=docname)

        # Keep the original URI available for later extension hooks, but do not
        # re-resolve the URI here: image collection/copying happens earlier in
        # the normal Sphinx image pipeline.
        image[AUTOIMAGE_ORIGINAL_URI] = image.get(AUTOIMAGE_ORIGINAL_URI, image.get("uri"))


def _add_auto_height(attributes: dict[str, Any]) -> None:
    style = attributes.get("style", "").rstrip()
    if re.search(r"(?:^|;)\s*height\s*:\s*auto\s*(?:!\s*important\s*)?(?:;|$)", style, re.IGNORECASE):
        return

    _append_inline_style(attributes, "height: auto")


def _append_inline_style(attributes: dict[str, Any], declaration: str) -> None:
    style = attributes.get("style", "").rstrip()
    if style and not style.endswith(";"):
        style += ";"
    attributes["style"] = f"{style} {declaration};".lstrip()


def _register_html_translator(app: Sphinx) -> None:
    if _builder_format(app) != "html":
        return

    configured_margin = app.config.autoimage_figure_margin
    if isinstance(configured_margin, int) and configured_margin != 0:
        configured_margin = f"{configured_margin}px"
    try:
        default_margin = _parse_figure_margin(str(configured_margin))
    except ValueError as exc:
        raise AutoimageConfigError(f"invalid autoimage_figure_margin: {exc}") from exc

    auto_height = app.config.autoimage_auto_height
    translator_class = app.builder.get_translator_class()

    class AutoimageHTMLTranslator(translator_class):
        def starttag(
            self, node: nodes.Element, tagname: str, suffix: str = "\n", empty: bool = False, **attributes: Any
        ) -> str:
            if (
                auto_height
                and isinstance(node, nodes.image)
                and tagname.lower() in {"img", "object", "video"}
                and node.get(AUTOIMAGE_NODE_FLAG)
            ):
                _add_auto_height(attributes)
            if isinstance(node, nodes.figure) and tagname.lower() == "figure" and AUTOFIGURE_MARGIN in node:
                margin = node[AUTOFIGURE_MARGIN] or default_margin
                _append_inline_style(attributes, f"margin: {margin}")
            return super().starttag(node, tagname, suffix, empty=empty, **attributes)

        def prepare_svg(self, code: str, node: nodes.Element, attributes: dict[str, Any]) -> str:
            # Recent Docutils versions serialize embedded SVG separately.
            if auto_height and node.get(AUTOIMAGE_NODE_FLAG):
                _add_auto_height(attributes)
            return super().prepare_svg(code, node, attributes)

    app.set_translator(app.builder.name, AutoimageHTMLTranslator, override=True)


def setup(app: Sphinx) -> dict[str, Any]:
    app.add_directive("autoimage", Autoimage)
    app.add_directive("autofigure", Autofigure)

    app.add_config_value("autoimage_sources", ".", "env", types=[str, list, tuple, Path])
    app.add_config_value("autoimage_scales", {}, "", types=[dict])
    app.add_config_value("autoimage_default_align", "center", "env", types=[str])
    app.add_config_value("autoimage_warn_on_scale_fallback", True, "env", types=[bool])
    app.add_config_value("autoimage_auto_height", True, "html", types=[bool])
    app.add_config_value("autoimage_figure_margin", 0, "html", types=[str, int])

    app.connect("builder-inited", _register_html_translator, priority=800)
    app.connect("doctree-resolved", resolve_autoimages)

    return {
        "version": get_extension_version(),
        "env_version": 3,
        "parallel_read_safe": True,
        "parallel_write_safe": True,
    }

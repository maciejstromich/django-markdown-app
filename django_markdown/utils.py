"""Markdown utils."""

import json
import logging
import pickle
import subprocess
import sys

import markdown as markdown_module
import nh3
from django.core.exceptions import ImproperlyConfigured
from django.template import loader
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.html import escape
from django.utils.safestring import mark_safe

from . import settings
from ._render_worker import BOOTSTRAP

logger = logging.getLogger(__name__)

MAX_MARKDOWN_LENGTH = 256 * 1024  # 256 KB

# Extra seconds the child process gets to start Python and import Markdown
# before the parent kills it. The render itself is limited inside the child.
_CHILD_STARTUP_ALLOWANCE = 10

# Same escapes as django.utils.html.json_script: stops "</script>" or "<!--"
# inside a value from ending or confusing the surrounding <script> element.
_JSON_SCRIPT_ESCAPES = {
    ord("<"): "\\u003C",
    ord(">"): "\\u003E",
    ord("&"): "\\u0026",
}


class MarkdownRenderError(Exception):
    """The text cannot be rendered within the configured limits."""


def json_for_script(value):
    """Serialise value as JSON that is safe to place inside a <script> element."""
    return mark_safe(json.dumps(value).translate(_JSON_SCRIPT_ESCAPES))


def markdown(
    value,
    extensions=settings.MARKDOWN_EXTENSIONS,
    extension_configs=settings.MARKDOWN_EXTENSION_CONFIGS,
    sanitize=True,
):
    """Render markdown over a given value, optionally using various extensions.

    Default extensions could be defined with MARKDOWN_EXTENSIONS option.

    HTML output is sanitized with nh3 by default. Pass sanitize=False only
    for trusted content.

    Text nested too deeply for Python-Markdown is shown escaped in a <pre>
    block instead of raising. This renders in-process with no time limit, so
    validate stored text with ``validate_markdown`` (MarkdownField does this)
    and use ``render_bounded`` for text nobody has checked yet.

    :returns: A rendered markdown

    """
    text = force_str(value)[:MAX_MARKDOWN_LENGTH]
    try:
        html = markdown_module.markdown(
            text, extensions=extensions, extension_configs=extension_configs
        )
    except RecursionError:
        logger.warning("Markdown is nested too deeply to render; showing plain text")
        return mark_safe(f"<pre>{escape(text)}</pre>")
    if sanitize:
        html = nh3.clean(html)
    return mark_safe(html)


def render_bounded(
    value,
    extensions=None,
    extension_configs=None,
    sanitize=True,
    timeout=None,
):
    """Render markdown in a child process that is stopped after ``timeout`` seconds.

    Python-Markdown slows down quadratically or worse on some inputs (in 3.10,
    2 KB of backticks takes over 10 seconds; in 3.11, 64 KB of "[a](" still
    takes over 20), so untrusted text must not be rendered in the web process
    without a limit.

    ``timeout`` defaults to MARKDOWN_RENDER_TIMEOUT. If that is None, this
    renders in-process like ``markdown`` and only the length limit applies.

    :raises MarkdownRenderError: when the text is too long, nested too deeply,
        or takes longer than the timeout to render.
    :returns: A rendered markdown

    """
    if extensions is None:
        extensions = settings.MARKDOWN_EXTENSIONS
    if extension_configs is None:
        extension_configs = settings.MARKDOWN_EXTENSION_CONFIGS
    if timeout is None:
        timeout = settings.MARKDOWN_RENDER_TIMEOUT

    text = force_str(value)
    if len(text) > MAX_MARKDOWN_LENGTH:
        raise MarkdownRenderError(f"it is longer than {MAX_MARKDOWN_LENGTH} characters")

    if timeout is None:
        try:
            html = markdown_module.markdown(
                text, extensions=extensions, extension_configs=extension_configs
            )
        except RecursionError:
            raise MarkdownRenderError("it is nested too deeply") from None
    else:
        html = _render_in_child(text, extensions, extension_configs, timeout)

    if sanitize:
        html = nh3.clean(html)
    return mark_safe(html)


def _too_slow(timeout):
    unit = "second" if timeout == 1 else "seconds"
    return f"it takes longer than {timeout:g} {unit} to render"


def _render_in_child(text, extensions, extension_configs, timeout):
    try:
        payload = pickle.dumps(
            {
                "text": text,
                "extensions": list(extensions),
                "extension_configs": dict(extension_configs),
                "timeout": timeout,
            }
        )
    except (pickle.PicklingError, TypeError, AttributeError) as exc:
        raise ImproperlyConfigured(
            "MARKDOWN_EXTENSIONS and MARKDOWN_EXTENSION_CONFIGS must be picklable "
            f"to render markdown under MARKDOWN_RENDER_TIMEOUT ({exc}). Make them "
            "picklable or set MARKDOWN_RENDER_TIMEOUT = None."
        ) from exc

    outer = pickle.dumps({"sys_path": list(sys.path), "payload": payload})
    try:
        proc = subprocess.run(
            [settings.MARKDOWN_PYTHON_EXECUTABLE, "-c", BOOTSTRAP],
            input=outer,
            capture_output=True,
            timeout=timeout + _CHILD_STARTUP_ALLOWANCE,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise MarkdownRenderError(_too_slow(timeout)) from None
    except OSError as exc:
        raise ImproperlyConfigured(
            "Can't start MARKDOWN_PYTHON_EXECUTABLE "
            f"({settings.MARKDOWN_PYTHON_EXECUTABLE!r}) to render markdown: {exc}"
        ) from exc

    try:
        result = json.loads(proc.stdout)
    except ValueError:
        logger.error(
            "Markdown render process failed (exit %s): %s",
            proc.returncode,
            proc.stderr.decode("utf-8", "replace")[-2000:],
        )
        raise MarkdownRenderError("the markdown renderer failed") from None

    status = result.get("status")
    if status == "ok":
        return result["html"]
    if status == "timeout":
        raise MarkdownRenderError(_too_slow(timeout))
    if status == "recursion":
        raise MarkdownRenderError("it is nested too deeply")
    logger.error("Markdown render failed: %s", result.get("message"))
    raise MarkdownRenderError("the markdown renderer failed")


def editor_js_initialization(selector, **extra_settings):
    """Return script tag with initialization code."""

    init_template = loader.get_template(settings.MARKDOWN_EDITOR_INIT_TEMPLATE)

    options = dict(
        previewParserPath=reverse("django_markdown_preview"),
        **settings.MARKDOWN_EDITOR_SETTINGS,
    )
    options.update(extra_settings)
    config = {"selector": selector, "extra_settings": options}
    ctx = dict(config_json=json_for_script(config))
    return init_template.render(ctx)

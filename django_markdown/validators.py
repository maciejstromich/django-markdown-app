"""Validators for markdown text."""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from .utils import MarkdownRenderError, render_bounded


def validate_markdown(value):
    """Reject text that is too long, nested too deeply, or too slow to render.

    The text is rendered once in a child process under MARKDOWN_RENDER_TIMEOUT,
    so text that passes renders quickly wherever it is displayed later.
    """
    if not value:
        return
    try:
        render_bounded(value, sanitize=False)
    except MarkdownRenderError as exc:
        raise ValidationError(
            _(
                "This text can't be rendered as markdown because %(reason)s. "
                "The usual causes are long runs of backticks, many unclosed "
                "brackets, or very deep list nesting."
            ),
            code="markdown_too_complex",
            params={"reason": str(exc)},
        ) from exc

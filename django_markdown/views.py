"""Supports preview."""

from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.csrf import csrf_protect

from . import settings
from .utils import MarkdownRenderError, render_bounded


@csrf_protect
def preview(request):
    """Render preview page.

    The text is rendered in a child process under MARKDOWN_RENDER_TIMEOUT,
    because it has not been validated yet.

    :returns: A rendered preview

    """
    if settings.MARKDOWN_PROTECT_PREVIEW:
        user = getattr(request, "user", None)
        if not user or not user.is_staff:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())

    content = request.POST.get("data", "No content posted")
    try:
        html = render_bounded(content)
    except MarkdownRenderError as exc:
        return HttpResponseBadRequest(
            f"Can't preview this text because {exc}.", content_type="text/plain"
        )

    return render(
        request,
        settings.MARKDOWN_PREVIEW_TEMPLATE,
        dict(
            content=content,
            html=html,
            css=settings.MARKDOWN_STYLE,
        ),
    )

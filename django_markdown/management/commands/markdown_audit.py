"""Audit text already stored in MarkdownFields."""

import re

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from django_markdown.models import MarkdownField
from django_markdown.utils import MarkdownRenderError, render_bounded

# An HTML start or end tag. Markdown autolinks such as <https://...> and
# <user@example.com> don't match, because the name must be followed by
# whitespace, "/" or ">".
HTML_TAG_RE = re.compile(r"<\s*/?\s*([a-zA-Z][a-zA-Z0-9-]*)(?=[\s/>])[^>]*>")
DANGEROUS_RE = re.compile(
    r"<\s*(script|iframe|object|embed|svg|math|style|link|meta|base|form)\b"
    r"|\bon[a-z]+\s*=|javascript\s*:|vbscript\s*:|data\s*:\s*text/html",
    re.IGNORECASE,
)


def find_problems(value, timeout=None, render=True):
    """Return a list of problems with one stored markdown value."""
    problems = []
    if render:
        try:
            render_bounded(value, sanitize=False, timeout=timeout)
        except MarkdownRenderError as exc:
            problems.append(f"can't render: {exc}")
    dangerous = DANGEROUS_RE.search(value)
    if dangerous:
        problems.append(f"dangerous HTML: {_snippet(value, dangerous.start())!r}")
    else:
        tag = HTML_TAG_RE.search(value)
        if tag:
            problems.append(f"raw HTML: {_snippet(value, tag.start())!r}")
    return problems


def _snippet(value, start, width=80):
    return value[start : start + width]


class Command(BaseCommand):
    help = (
        "Check every stored MarkdownField value. Reports text that is too long, "
        "too deeply nested or too slow to render (it would stall the pages that "
        "show it) and text containing raw HTML (shown unsanitized by older "
        "versions of django-markdown-app). Exits with an error if anything is "
        "found. Read-only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--timeout",
            type=float,
            default=None,
            help="Render time limit per value in seconds "
            "(default: MARKDOWN_RENDER_TIMEOUT).",
        )
        parser.add_argument(
            "--skip-render",
            action="store_true",
            help="Only look for raw HTML; don't render each value.",
        )

    def handle(self, *args, timeout=None, skip_render=False, **options):
        checked = flagged = 0
        for model in apps.get_models():
            for field in model._meta.concrete_fields:
                if not isinstance(field, MarkdownField):
                    continue
                rows = (
                    model._default_manager.exclude(**{f"{field.attname}__isnull": True})
                    .exclude(**{field.attname: ""})
                    .values_list("pk", field.attname)
                )
                for pk, value in rows.iterator():
                    checked += 1
                    problems = find_problems(
                        value, timeout=timeout, render=not skip_render
                    )
                    if problems:
                        flagged += 1
                        label = f"{model._meta.label}.{field.name} pk={pk}"
                        for problem in problems:
                            self.stdout.write(f"{label}: {problem}")

        self.stdout.write(f"Checked {checked} values, {flagged} with problems.")
        if flagged:
            raise CommandError(f"{flagged} stored markdown values need attention.")

import json
import re
import subprocess
import time
from io import StringIO
from unittest import mock

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.template import Context, Template
from django.test import Client, TestCase

from django_markdown import _render_worker
from django_markdown import settings as md_settings
from django_markdown.management.commands.markdown_audit import find_problems
from django_markdown.models import MarkdownField
from django_markdown.templatetags.django_markdown import markdown as markdown_tag  # noqa
from django_markdown.utils import (
    MAX_MARKDOWN_LENGTH,
    MarkdownRenderError,
    editor_js_initialization,
    render_bounded,
)
from django_markdown.utils import (
    markdown as markdown_util,
)
from django_markdown.validators import validate_markdown
from django_markdown.widgets import MarkdownWidget

# 32 KB that Python-Markdown takes many seconds to render: over 10s in 3.10
# and still over 5s in 3.11 (which fixed the backtick and "[" blowups).
SLOW = "[a](" * 8192
# Markdown 3.10 and older raise RecursionError on deep nesting ("- " * 500);
# 3.11 caps nesting instead. Tests force the error so they don't depend on it.
RECURSION = mock.patch("markdown.markdown", side_effect=RecursionError)
# Ends a <script> element, or puts the parser in the double-escaped state.
BREAKOUT = "</script><script>alert(1)</script><!--<script>"
SHORT_TIMEOUT = 0.3


def short_render_timeout():
    return mock.patch.object(md_settings, "MARKDOWN_RENDER_TIMEOUT", SHORT_TIMEOUT)


def editor_configs(html):
    """Return the raw text of each editor config <script> block."""
    return re.findall(
        r'<script type="application/json" class="markItUpEditorConfig">(.*?)</script>',
        html,
        re.DOTALL,
    )


class DjangoMarkdownTagsTest(TestCase):
    def test_markdown_tag(self):
        html = markdown_tag(
            "| header 1 | header 2 |\n| ----     | ----     |\n| data     | data     |",
            "tables",
        )

        expected = (
            "<table>\n<thead>\n<tr>\n<th>header 1</th>\n"
            "<th>header 2</th>\n</tr>\n</thead>\n<tbody>\n"
            "<tr>\n<td>data</td>\n<td>data</td>\n</tr>\n</tbody>\n"
            "</table>"
        )
        self.assertEqual(html, expected)


class DjangoMarkdownUtilsTest(TestCase):
    def test_markdown_util(self):
        html = markdown_util("**test**")
        expected = "<p><strong>test</strong></p>"

        self.assertEqual(html, expected)

    def test_xss_sanitized_by_default(self):
        html = markdown_util('<script>alert("xss")</script>')
        self.assertNotIn("<script>", html)

    def test_xss_unsafe_allows_scripts(self):
        html = markdown_util('<script>alert("xss")</script>', sanitize=False)
        self.assertIn("<script>", html)

    def test_deep_nesting_renders_as_escaped_text(self):
        with RECURSION:
            html = markdown_util("- - - a <b>x</b>")
        self.assertTrue(html.startswith("<pre>"))
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("<b>", html)


class RenderBoundedTest(TestCase):
    def test_renders_like_markdown(self):
        self.assertEqual(render_bounded("**test**"), markdown_util("**test**"))

    def test_sanitizes_by_default(self):
        self.assertNotIn("<script>", render_bounded('<script>alert("xss")</script>'))

    def test_extensions_work_in_child_process(self):
        html = render_bounded("| a |\n| - |\n| b |", extensions=["tables"])
        self.assertIn("<table>", html)

    def test_slow_text_is_stopped_at_timeout(self):
        start = time.monotonic()
        with self.assertRaisesRegex(MarkdownRenderError, "longer than 0.3 seconds"):
            render_bounded(SLOW, timeout=SHORT_TIMEOUT)
        self.assertLess(time.monotonic() - start, 5)

    def test_worker_reports_recursion(self):
        payload = {"text": "x", "extensions": [], "extension_configs": {}, "timeout": 1}
        with RECURSION:
            self.assertEqual(_render_worker.render(payload), {"status": "recursion"})

    def test_recursion_in_child_is_rejected(self):
        done = subprocess.CompletedProcess([], 0, b'{"status": "recursion"}', b"")
        with (
            mock.patch("django_markdown.utils.subprocess.run", return_value=done),
            self.assertRaisesRegex(MarkdownRenderError, "nested too deeply"),
        ):
            render_bounded("- - - a")

    def test_too_long_is_rejected(self):
        with self.assertRaisesRegex(MarkdownRenderError, "longer than"):
            render_bounded("a" * (MAX_MARKDOWN_LENGTH + 1))

    def test_timeout_none_renders_in_process(self):
        with (
            mock.patch.object(md_settings, "MARKDOWN_RENDER_TIMEOUT", None),
            mock.patch("django_markdown.utils.subprocess.run") as run,
        ):
            self.assertEqual(render_bounded("*x*"), "<p><em>x</em></p>")
            with RECURSION, self.assertRaisesRegex(MarkdownRenderError, "too deeply"):
                render_bounded("- - - a")
        run.assert_not_called()

    def test_unpicklable_extension_config_is_reported(self):
        with self.assertRaises(ImproperlyConfigured):
            render_bounded(
                "# x",
                extensions=["toc"],
                extension_configs={"toc": {"slugify": lambda value, sep: value}},
            )

    def test_missing_python_executable_is_reported(self):
        with (
            mock.patch.object(
                md_settings, "MARKDOWN_PYTHON_EXECUTABLE", "/nonexistent/python"
            ),
            self.assertRaisesRegex(ImproperlyConfigured, "MARKDOWN_PYTHON_EXECUTABLE"),
        ):
            render_bounded("# x")


class EditorConfigEscapingTest(TestCase):
    """The editor config JSON must not be able to end its <script> element."""

    def assertConfigSafe(self, html, expected_selector):
        configs = editor_configs(html)
        self.assertEqual(len(configs), 1, html)
        raw = configs[0]
        self.assertNotIn("<", raw)
        self.assertNotIn(">", raw)
        self.assertEqual(json.loads(raw)["selector"], expected_selector)
        return json.loads(raw)

    def test_widget_id(self):
        html = MarkdownWidget().render("body", "", attrs={"id": "x" + BREAKOUT})
        self.assertConfigSafe(html, "#x" + BREAKOUT)

    def test_formset_prefix(self):
        form_class = type(
            "NoteForm", (forms.Form,), {"body": forms.CharField(widget=MarkdownWidget)}
        )
        formset = forms.formset_factory(form_class)(prefix="p" + BREAKOUT)
        html = str(formset.forms[0]["body"])
        self.assertConfigSafe(html, "#id_p" + BREAKOUT + "-0-body")

    def test_markdown_editor_tag(self):
        template = Template("{% load django_markdown %}{% markdown_editor sel %}")
        html = template.render(Context({"sel": "#a" + BREAKOUT}))
        self.assertConfigSafe(html, "#a" + BREAKOUT)

    def test_extra_settings(self):
        html = editor_js_initialization("#id", note=BREAKOUT)
        config = self.assertConfigSafe(html, "#id")
        self.assertEqual(config["extra_settings"]["note"], BREAKOUT)


class ValidateMarkdownTest(TestCase):
    def test_accepts_normal_and_empty_text(self):
        validate_markdown("# Release 1.0\n\n- fixed [bug](https://example.com)")
        validate_markdown("")
        validate_markdown(None)

    def test_rejects_slow_text(self):
        with short_render_timeout(), self.assertRaises(ValidationError) as ctx:
            validate_markdown(SLOW)
        self.assertEqual(ctx.exception.code, "markdown_too_complex")

    def test_rejects_deep_nesting(self):
        too_deep = MarkdownRenderError("it is nested too deeply")
        with (
            mock.patch(
                "django_markdown.validators.render_bounded", side_effect=too_deep
            ),
            self.assertRaisesRegex(ValidationError, "nested too deeply"),
        ):
            validate_markdown("- - - a")

    def test_rejects_too_long_text(self):
        with self.assertRaises(ValidationError):
            validate_markdown("a" * (MAX_MARKDOWN_LENGTH + 1))

    def test_markdown_field_runs_validator(self):
        with short_render_timeout(), self.assertRaises(ValidationError):
            MarkdownField().clean(SLOW, None)
        self.assertEqual(MarkdownField().clean("*ok*", None), "*ok*")

    def test_validator_not_in_migrations(self):
        _, _, _, kwargs = MarkdownField().deconstruct()
        self.assertNotIn("validators", kwargs)


class DjangoMarkdownViewsTest(TestCase):
    url = "/markdown/preview/"

    def setUp(self):
        self.data = {"data": "# header \n *test*"}

    def unprotected(self):
        return mock.patch.object(md_settings, "MARKDOWN_PROTECT_PREVIEW", False)

    def test_preview_protected_by_default(self):
        self.assertTrue(md_settings.MARKDOWN_PROTECT_PREVIEW)

    def test_preview_anonymous_redirected(self):
        response = self.client.post(self.url, data=self.data)
        self.assertEqual(response.status_code, 302)

    def test_preview_non_staff_redirected(self):
        User.objects.create_user("plain", password="pw")
        self.assertTrue(self.client.login(username="plain", password="pw"))
        response = self.client.post(self.url, data=self.data)
        self.assertEqual(response.status_code, 302)

    def test_preview_staff_allowed(self):
        User.objects.create_user("staff", password="pw", is_staff=True)
        self.assertTrue(self.client.login(username="staff", password="pw"))
        response = self.client.post(self.url, data=self.data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>header</h1>")

    def test_preview_requires_csrf_token(self):
        User.objects.create_user("staff", password="pw", is_staff=True)
        client = Client(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="staff", password="pw"))
        response = client.post(self.url, data=self.data)
        self.assertEqual(response.status_code, 403)

    def test_preview_get_empty_request(self):
        with self.unprotected():
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No content posted")
        self.assertContains(response, "preview.css")

    def test_preview_unprotected_allows_anonymous(self):
        with self.unprotected():
            response = self.client.post(self.url, data=self.data)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>header</h1>")

    def test_preview_xss_sanitized(self):
        data = {"data": '<script>alert("xss")</script>'}
        with self.unprotected():
            response = self.client.post(self.url, data=data)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<script>")

    def test_preview_too_large(self):
        data = {"data": "a" * (MAX_MARKDOWN_LENGTH + 1)}
        with self.unprotected():
            response = self.client.post(self.url, data=data)
        self.assertEqual(response.status_code, 400)

    def test_preview_too_slow(self):
        start = time.monotonic()
        with self.unprotected(), short_render_timeout():
            response = self.client.post(self.url, data={"data": SLOW})
        self.assertEqual(response.status_code, 400)
        self.assertLess(time.monotonic() - start, 5)


class DjangoMarkdownWidgetTest(TestCase):
    def test_markdown_widget(self):
        """test MarkdownWidget.render"""

        form = forms.Form()
        form.fields["test_field"] = forms.CharField(label="test", widget=MarkdownWidget)

        template = Template("{% load django_markdown %}<html>{{ form }}</html>")
        html = template.render(Context({"form": form}))

        self.assertIn("previewParserPath", html)
        self.assertIn("/markdown/preview/", html)


class MarkdownAuditTest(TestCase):
    def test_find_problems(self):
        self.assertEqual(find_problems("# ok\n\nSee <https://example.com>."), [])
        self.assertIn(
            "dangerous HTML", find_problems("<img src=x onerror=alert(1)>")[0]
        )
        self.assertIn("dangerous HTML", find_problems("[x](javascript:alert(1))")[0])
        self.assertIn("raw HTML", find_problems("a <b>bold</b> word")[0])
        self.assertIn("can't render", find_problems(SLOW, timeout=SHORT_TIMEOUT)[0])
        self.assertEqual(find_problems(SLOW, render=False), [])

    def test_command_reports_problems(self):
        from tests.models import Note

        Note.objects.create(body="# fine")
        bad = Note.objects.create(body="<script>alert(1)</script>")
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("markdown_audit", stdout=out)
        self.assertIn(f"tests.Note.body pk={bad.pk}: dangerous HTML", out.getvalue())
        self.assertIn("Checked 2 values, 1 with problems.", out.getvalue())

    def test_command_passes_clean_data(self):
        from tests.models import Note

        Note.objects.create(body="# fine")
        Note.objects.create(body=None)
        out = StringIO()
        call_command("markdown_audit", "--skip-render", stdout=out)
        self.assertIn("Checked 1 values, 0 with problems.", out.getvalue())

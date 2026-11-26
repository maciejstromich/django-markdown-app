from django.db import models

from django_markdown.models import MarkdownField


class Note(models.Model):
    body = MarkdownField(blank=True, null=True)

    class Meta:
        app_label = "tests"

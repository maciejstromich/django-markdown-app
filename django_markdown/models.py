from typing import ClassVar

from django.db import models

from .fields import MarkdownFormField
from .validators import validate_markdown


class MarkdownField(models.TextField):
    # Model-level so ModelForms, the admin, DRF ModelSerializers and
    # full_clean() all reject text that would be too slow to render. Kept in
    # default_validators so it never appears in migrations.
    default_validators: ClassVar[list] = [validate_markdown]

    def formfield(self, **kwargs):
        defaults = {"form_class": MarkdownFormField}
        defaults.update(kwargs)
        return super(MarkdownField, self).formfield(**defaults)

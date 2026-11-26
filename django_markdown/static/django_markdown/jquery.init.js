// Starting from Django 1.6+, jQuery is only available as 'django' object attribute.
// Unfortunately, it's not compatible with markitup.js library because it needs global jQuery variable to be initialized.
jQuery = jQuery || django.jQuery;

// The CSRF token for preview requests is added in editor.js, only to
// same-origin preview POSTs. Don't install a global $.ajaxSetup here: it
// would send the token with every jQuery request on the page, to any origin.

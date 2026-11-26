jQuery(function ($) {
    var previewPaths = [];

    // Prefer the token {% csrf_token %} renders into the page: it works even
    // with CSRF_COOKIE_HTTPONLY = True. Fall back to Django's default cookie.
    function csrfToken() {
        var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) {
            return input.value;
        }
        var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : null;
    }

    function isSameOrigin(url) {
        try {
            return new URL(url, document.baseURI).origin === window.location.origin;
        } catch (e) {
            return false;
        }
    }

    // Send the CSRF token only with markItUp's preview POSTs to this site.
    $.ajaxPrefilter(function (options, originalOptions, jqXHR) {
        if (!/^post$/i.test(options.type || "") ||
                previewPaths.indexOf(originalOptions.url) === -1 ||
                !isSameOrigin(options.url)) {
            return;
        }
        var token = csrfToken();
        if (token) {
            jqXHR.setRequestHeader("X-CSRFToken", token);
        }
    });

    $('script.markItUpEditorConfig').each(function (i, config_element) {
        var config = JSON.parse(config_element.textContent);
        var extra = config["extra_settings"] || {};
        if (extra.previewParserPath) {
            previewPaths.push(extra.previewParserPath);
        }
        var elements;
        try {
            // Unlike $(string), querySelectorAll never turns the string into HTML.
            elements = document.querySelectorAll(config["selector"]);
        } catch (e) {
            return;
        }
        $(elements).each(function (k, el) {
            var $el = $(el);
            if (!$el.hasClass("markItUpEditor")) {
                $el.markItUp(mySettings, extra);
            }
        });
    });
});

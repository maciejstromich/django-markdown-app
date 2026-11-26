"""Render one markdown text in a child process under a time limit.

``django_markdown.utils.render_bounded`` starts a child interpreter whose
bootstrap copies the parent's ``sys.path`` and then calls ``main`` with the
unpickled payload; ``main`` writes one JSON object to stdout. This module must
not import Django: the child has no settings configured.
"""

import json
import signal
import sys


class _Timeout(BaseException):
    """BaseException, so an ``except Exception`` inside Markdown can't swallow it."""


def _on_alarm(signum, frame):
    raise _Timeout()


def render(payload):
    """Return a JSON-serialisable result for the payload sent by the parent."""
    import markdown

    timeout = payload["timeout"]
    # Python-Markdown is pure Python, so SIGALRM interrupts it promptly. Where
    # setitimer is missing (Windows) the parent's hard timeout still applies.
    use_alarm = hasattr(signal, "setitimer")
    if use_alarm:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        html = markdown.markdown(
            payload["text"],
            extensions=payload["extensions"],
            extension_configs=payload["extension_configs"],
        )
    except _Timeout:
        return {"status": "timeout"}
    except RecursionError:
        return {"status": "recursion"}
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        return {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
    finally:
        if use_alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
    return {"status": "ok", "html": html}


def main(payload):
    sys.stdout.write(json.dumps(render(payload)))
    sys.stdout.flush()


# Run with ``python -c BOOTSTRAP``. The outer pickle holds only builtins, so it
# loads before sys.path is set; the inner one may reference extension classes
# that are importable only from the parent's sys.path.
BOOTSTRAP = (
    "import pickle, sys\n"
    "outer = pickle.load(sys.stdin.buffer)\n"
    "sys.path[:0] = [p for p in outer['sys_path'] if p not in sys.path]\n"
    "from django_markdown._render_worker import main\n"
    "main(pickle.loads(outer['payload']))\n"
)

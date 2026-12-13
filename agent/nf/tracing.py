"""traceroot wrapper: init() once, span(name, **attrs) context manager, one trace per run.

Usage:
    from nf import tracing
    tracing.init()
    with tracing.run("Megan"):            # root span 'never_forget.run'
        with tracing.span("guard.check_price", price=32.0) as sp:
            sp.output({"allowed": True})
    tracing.flush()
Safe no-op if TRACEROOT_API_KEY is missing.
"""
from __future__ import annotations
import contextlib, contextvars, json, os, subprocess, threading
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path.home() / "hack" / ".env", override=False)
except Exception:
    pass

REPO = "TomerWeissman/personal-agent-hackathon"
RUN_NAME = "never_forget.run"
_lock = threading.Lock()
_inited = False
_enabled = False


def _git_ref() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def init() -> bool:
    """Initialize traceroot once. Returns True if traces will be sent."""
    global _inited, _enabled
    with _lock:
        if _inited:
            return _enabled
        _inited = True
        os.environ.setdefault("TRACEROOT_GIT_REPO", REPO)
        os.environ.setdefault("TRACEROOT_GIT_REF", _git_ref())
        if not os.environ.get("TRACEROOT_API_KEY"):
            return False
        try:
            import traceroot
            traceroot.initialize(git_repo=os.environ["TRACEROOT_GIT_REPO"], git_ref=os.environ["TRACEROOT_GIT_REF"])
            _enabled = True
        except Exception as e:  # tracing must never break the agent
            print(json.dumps({"kind": "log", "msg": f"traceroot init failed: {type(e).__name__}"}))
            _enabled = False
        return _enabled


def _jsonable(v):
    try:
        json.dumps(v)
        return v
    except TypeError:
        if hasattr(v, "__dataclass_fields__"):
            from dataclasses import asdict
            return asdict(v)
        return str(v)


class _Span:
    def __init__(self, otel_span=None):
        self._s = otel_span

    def set(self, **attrs):
        if self._s is not None:
            from traceroot.utils import set_span_attribute
            for k, v in attrs.items():
                set_span_attribute(self._s, f"nf.{k}", _jsonable(v))

    def output(self, value):
        if self._s is not None:
            from traceroot.utils import set_span_attribute
            from traceroot.span_attributes import SpanAttributes
            set_span_attribute(self._s, SpanAttributes.SPAN_OUTPUT, _jsonable(value))

    def error(self, exc: BaseException):
        if self._s is not None:
            from opentelemetry.trace import Status, StatusCode
            self._s.set_status(Status(StatusCode.ERROR, str(exc)))
            self._s.record_exception(exc)


@contextlib.contextmanager
def span(name: str, kind: str = "span", **attrs):
    """Context manager: a traceroot span with attrs recorded as its input. Yields an object with
    .output(value), .set(**attrs), .error(exc). kind in {'span','agent','tool','llm'}."""
    if not init():
        yield _Span(None)
        return
    from opentelemetry import trace
    from traceroot.constants import TRACEROOT_TRACER_NAME
    from traceroot.span_attributes import SpanAttributes
    from traceroot.utils import set_span_attribute
    tracer = trace.get_tracer(TRACEROOT_TRACER_NAME)
    with tracer.start_as_current_span(name) as s:
        s.set_attribute(SpanAttributes.SPAN_TYPE, kind)
        if attrs:
            set_span_attribute(s, SpanAttributes.SPAN_INPUT, {k: _jsonable(v) for k, v in attrs.items()})
        w = _Span(s)
        try:
            yield w
        except BaseException as e:
            w.error(e)
            raise


@contextlib.contextmanager
def run(friend: str = "", **attrs):
    """Root span for one agent run: 'never_forget.run'."""
    with span(RUN_NAME, kind="agent", friend=friend, **attrs) as s:
        yield s


def submit(executor, fn, *args, **kwargs):
    """executor.submit that keeps the current trace context (so thread spans nest under the run)."""
    ctx = contextvars.copy_context()
    return executor.submit(ctx.run, fn, *args, **kwargs)


def flush():
    if _enabled:
        try:
            import traceroot
            traceroot.flush()
        except Exception:
            pass


def shutdown():
    if _enabled:
        try:
            import traceroot
            traceroot.flush(); traceroot.shutdown()
        except Exception:
            pass

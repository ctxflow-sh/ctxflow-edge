"""Record reads (C7): which records a tool returned, never their content.

`data_read` builds the `ctxflow.data.*` attributes of one read (a table or an endpoint, the ids and
the versions of the records); `declare_data_read` writes them on the current span, which is the span
of the tool. The SDK never parses the tool result: the app says what it read.

Ids go out as the app declares them. If a key is personal data, pass a surrogate id.
"""

import logging
from collections.abc import Callable, Sequence
from typing import ParamSpec

from ctxflow_semconv import (
    DATA_KIND,
    DATA_RECORD_IDS,
    DATA_RECORD_VERSIONS,
    DATA_ROW_COUNT,
    DATA_SOURCE,
    DATA_STATUS,
    DATA_TRUNCATED,
    SOURCE_TITLE,
    DataKind,
    DataStatus,
)
from opentelemetry import trace
from opentelemetry.util.types import AttributeValue

from ctxflow_otel.identity import _clean_title
from ctxflow_otel.text import as_id

__all__ = ["data_read", "declare_data_read"]

_log = logging.getLogger(__name__)
_warned: set[str] = set()


def _ids(values: object) -> list[str]:
    """One entry per position; a position that is not an id (see `as_id`) is `""`."""
    if not isinstance(values, Sequence) or isinstance(values, str | bytes):
        return []
    return [as_id(v) for v in values]


def data_read(  # noqa: PLR0913 - the signature of the C7 read: one argument per attribute
    kind: str,
    source: str,
    ids: Sequence[str | int],
    versions: Sequence[str | int] | None = None,
    *,
    status: str | None = None,
    row_count: int | None = None,
    truncated: bool | None = None,
    title: str | None = None,
) -> dict[str, AttributeValue]:
    """The C7 attributes of a read of `source` (`"sql"` or `"api"`) that returned the records `ids`.

    Ids and versions keep their positions: an entry that is not text or an integer becomes `""`
    (the core skips it and keeps the rank), and versions are never padded or trimmed. `{}` if
    `source` is empty. Optional values that are invalid (`kind`, `status`, a negative or boolean
    `row_count`, a title that is empty or longer than 256 characters once trimmed) are left out.
    """
    if not isinstance(source, str) or not source:
        return {}
    attrs: dict[str, AttributeValue] = {}
    if isinstance(kind, str) and kind in set(DataKind):
        attrs[DATA_KIND] = str(kind)
    attrs[DATA_SOURCE] = source
    attrs[DATA_RECORD_IDS] = _ids(ids)
    if versions is not None:
        attrs[DATA_RECORD_VERSIONS] = _ids(versions)
    if isinstance(status, str) and status in set(DataStatus):
        attrs[DATA_STATUS] = str(status)
    if isinstance(row_count, int) and not isinstance(row_count, bool) and row_count >= 0:
        attrs[DATA_ROW_COUNT] = row_count
    if isinstance(truncated, bool):
        attrs[DATA_TRUNCATED] = truncated
    if (clean := _clean_title(title)) is not None:
        attrs[SOURCE_TITLE] = clean
    return attrs


_P = ParamSpec("_P")


def _on_current_span(build: Callable[_P, dict[str, AttributeValue]]) -> Callable[_P, None]:
    """A function with the arguments of `build` that writes its result on the current span.

    With no active span, or one that is not recording (it ended or was sampled out), nothing is
    written and one warning per helper says so.
    """
    helper = f"declare_{build.__name__}"

    def declare(*args: _P.args, **kwargs: _P.kwargs) -> None:
        span = trace.get_current_span()
        if span.is_recording():
            span.set_attributes(build(*args, **kwargs))
        elif helper not in _warned:
            _warned.add(helper)
            why = (
                "there is no active span"
                if not span.get_span_context().is_valid
                else "the active span is not recording (it ended or was sampled out)"
            )
            _log.warning(
                "ctxflow: %s wrote nothing because %s. "
                "Call it inside the tool's execution, before the span ends.",
                helper,
                why,
            )

    declare.__doc__ = (
        "Write the attributes of `build` on the current span (call it inside the tool or the call)."
    )
    return declare


declare_data_read = _on_current_span(data_read)

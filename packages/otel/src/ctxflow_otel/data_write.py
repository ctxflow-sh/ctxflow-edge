"""Record writes (C7): which records an app or an ETL wrote and their new versions, never content.

`data_write` builds the `ctxflow.data.*` attributes of one write (a table or an endpoint, the ids
and the new versions of the records); `data_write_span` starts the `data.write` span with them. One
span carries a list of records. Whoever writes emits it: the app, or the ETL that loads the data.

Ids go out as the app declares them. If a key is personal data, pass a surrogate id.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from ctxflow_semconv import (
    DATA_OPERATION,
    DATA_RECORD_IDS,
    DATA_RECORD_VERSIONS,
    DATA_SOURCE,
    DATA_WRITE_SPAN,
    PIPELINE_ID,
    DataOperation,
)
from opentelemetry import trace
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from ctxflow_otel._version import dist_version
from ctxflow_otel.data_read import _ids
from ctxflow_otel.identity import current_pipeline_id

__all__ = ["data_write", "data_write_span"]


def data_write(
    source: str,
    ids: Sequence[str | int],
    versions: Sequence[str | int] | None = None,
) -> dict[str, AttributeValue]:
    """The C7 attributes of a write of the records `ids` of `source`, with their new `versions`.

    `ctxflow.data.operation` is `write`: it is what tells a write from a read.

    Same rules as `data_read`: ids and versions keep their positions (an entry that is not text or
    an integer becomes `""`), versions are never padded, and `{}` if `source` is empty.
    """
    if not isinstance(source, str) or not source:
        return {}
    attrs: dict[str, AttributeValue] = {
        DATA_SOURCE: source,
        DATA_OPERATION: DataOperation.WRITE.value,
        DATA_RECORD_IDS: _ids(ids),
    }
    if versions is not None:
        attrs[DATA_RECORD_VERSIONS] = _ids(versions)
    return attrs


@contextmanager
def data_write_span(
    source: str,
    ids: Sequence[str | int],
    versions: Sequence[str | int] | None = None,
) -> Iterator[Span]:
    """Run the block inside a `data.write` span with `data_write(...)` as attributes.

    Call it after the write, with the new versions. Inside a `pipeline()` block the span also
    carries `ctxflow.pipeline.id`. An exception inside the block marks the span as an error and
    propagates.
    """
    attributes = data_write(source, ids, versions)
    if (pipeline_id := current_pipeline_id()) is not None:
        attributes[PIPELINE_ID] = pipeline_id
    tracer = trace.get_tracer("ctxflow_otel", dist_version("ctxflow-otel"))
    with tracer.start_as_current_span(DATA_WRITE_SPAN, attributes=attributes) as span:
        yield span

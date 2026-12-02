"""What a tool or a call does to the client system (C7): `read`, `write`, `update` or `delete`.

`data_operation` builds the `ctxflow.data.operation` attribute; `declare_data_operation` writes it
on the current span, which is the span of the tool or of the call (for example `POST /graphql`).
The SDK never looks at the call: the app says what it does.
"""

from ctxflow_semconv import DATA_OPERATION, DataOperation
from opentelemetry.util.types import AttributeValue

from ctxflow_otel.data_read import _on_current_span

__all__ = ["data_operation", "declare_data_operation"]


def data_operation(operation: str) -> dict[str, AttributeValue]:
    """The C7 attribute of a declared operation; `{}` if it is not one of the four values."""
    if isinstance(operation, str) and operation in set(DataOperation):
        return {DATA_OPERATION: str(operation)}
    return {}


declare_data_operation = _on_current_span(data_operation)

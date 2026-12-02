# ctxflow-semconv

ctxflow semantic conventions (C1-C7): Python constants, JSON Schema of span attributes and the content-key maps of OpenInference, OTel GenAI and OpenLLMetry. Generated from a single registry; no runtime dependencies.

```python
from ctxflow_semconv import SOURCE_ID, content_kind, attributes_schema
```

Documentation and the attribute reference: https://docs.ctxflow.sh. Release notes: `CHANGELOG.md` in the source distribution. Apache-2.0.

## Titles

`ctxflow.source_title` (`SOURCE_TITLE`) and `ctxflow.conversation.title` (`CONVERSATION_TITLE`) are optional, readable titles. A value is trimmed text of 1 to 256 characters; anything else should be left out. They are marked `gated` in the registry (`is_gated_key(key)`): not content, but they may name a person, so the consumer decides whether to keep them. Do not put the conversation title in baggage: baggage travels to other services.

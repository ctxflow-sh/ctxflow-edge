"""Application run by `test_llamaindex_postprocessors.py` in a fresh interpreter.

One query of a real LlamaIndex query engine that retrieves three nodes and keeps two with a node
postprocessor. With `init` it calls `ctxflow_otel.init()` and nothing else of ctxflow; with `auto`
it calls nothing (it is run under `ctxflow-instrument`). The models are LlamaIndex's mocks, so no
call leaves the machine. Prints as a JSON line the node ids the postprocessor received and kept.

Usage: `python llamaindex_postprocessors_app.py <own|reranker> <init|auto>`.
"""

import json
import sys
from typing import Any

import ctxflow_otel

if sys.argv[2] == "init":
    ctxflow_otel.init()

from llama_index.core import VectorStoreIndex  # noqa: E402
from llama_index.core.embeddings import MockEmbedding  # noqa: E402
from llama_index.core.llms import CompletionResponse, MockLLM  # noqa: E402
from llama_index.core.llms.callbacks import llm_completion_callback  # noqa: E402
from llama_index.core.postprocessor import StructuredLLMRerank  # noqa: E402
from llama_index.core.postprocessor.types import BaseNodePostprocessor  # noqa: E402
from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode  # noqa: E402

received: list[str] = []


class KeepFirstAndLast(BaseNodePostprocessor):
    """The application's own filter: it drops the node in the middle."""

    def _postprocess_nodes(
        self, nodes: list[NodeWithScore], query_bundle: QueryBundle | None = None
    ) -> list[NodeWithScore]:
        received.extend(n.node.node_id for n in nodes)
        return [nodes[0], nodes[-1]]


class RankingLLM(MockLLM):
    """`MockLLM` that answers the rerank prompt: the third document, then the second."""

    @llm_completion_callback()
    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        """The ranking as the JSON the reranker parses."""
        ranking = [{"document_number": 3, "relevance": 9}, {"document_number": 2, "relevance": 8}]
        return CompletionResponse(text=json.dumps({"documents": ranking}))


def main() -> None:
    """Index three nodes, run one query, print the ids."""
    nodes = [TextNode(id_=f"node-{i}", text=f"Text of node {i}.") for i in (1, 2, 3)]
    index = VectorStoreIndex(nodes, embed_model=MockEmbedding(embed_dim=8))
    postprocessor: BaseNodePostprocessor = (
        KeepFirstAndLast()
        if sys.argv[1] == "own"
        else StructuredLLMRerank(llm=RankingLLM(max_tokens=None), top_n=2)
    )
    engine = index.as_query_engine(
        llm=MockLLM(), similarity_top_k=3, node_postprocessors=[postprocessor]
    )
    response = engine.query("Which node?")
    kept = [n.node.node_id for n in response.source_nodes]
    print(json.dumps({"received": received, "kept": kept}))


if __name__ == "__main__":
    main()

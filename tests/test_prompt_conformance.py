"""Conformance of `prompt()`: the vectors of `prompt.json` and the shared behaviour cases.

Both run through the public API of the Python driver against the fake server of
`conformance/prompt_harness.py`. Each test names its rule (`docs/sdk-spec.md`, section 4.11).
"""

from functools import cache
from typing import Any

import pytest
from prompt_harness import (
    VECTOR_GROUPS,
    Observed,
    behaviour_cases,
    check,
    check_step,
    play,
    skip_reason,
    vector_case,
    vectors,
)

Json = dict[str, Any]
CASES = behaviour_cases()
VECTORS = vectors()


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_behaviour(case: Json) -> None:
    """The requests, the values, the warnings and the spans are the ones of the case."""
    if reason := skip_reason(case, "python"):
        pytest.skip(reason)
    problems = check(case, play(case))
    assert not problems, "\n".join([case["rule"], *problems])


@cache
def _group(group: str) -> tuple[Json, Observed]:
    script = vector_case(group, VECTORS[group])
    return script, play(script)


@pytest.mark.parametrize(
    ("group", "index"),
    [(g, i) for g in VECTOR_GROUPS for i in range(len(VECTORS[g]))],
    ids=[f"{g}: {v['name']}" for g in VECTOR_GROUPS for v in VECTORS[g]],
)
def test_vector(group: str, index: int) -> None:
    """The vector gives its expected value or error."""
    script, seen = _group(group)
    problems = check_step(script["steps"][index], seen.output["results"][index])
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("group", VECTOR_GROUPS)
def test_vector_group_has_no_side_effect(group: str) -> None:
    """One result per vector, no trace header on a download and no key in a log or an error."""
    script, seen = _group(group)
    problems = [p for p in check(script, seen) if not p.startswith("prompt ")]
    assert not problems, "\n".join(problems)

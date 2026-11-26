"""Fixtures: the real collector binary behind a real OTLP/HTTP stub standing in for core."""

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from _support import COLLECTOR, ROOT, STUB, Collector, free_port, stop, wait_port


@pytest.fixture(scope="session")
def collector_binary() -> Path:
    """The collector binary, always rebuilt by `make collector` (incremental) so it is never stale.

    Without Go: skip locally, fail in CI (`CI` is set there).
    """
    if shutil.which("go") is None:
        message = "Go is not installed: the collector binary cannot be built"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    built = subprocess.run(["make", "collector"], cwd=ROOT, capture_output=True, text=True)
    if built.returncode != 0:
        pytest.fail(f"make collector failed:\n{built.stdout[-1500:]}\n{built.stderr[-1500:]}")
    assert COLLECTOR.exists()
    return COLLECTOR


@contextmanager
def running_collector(binary: Path, tmp: Path) -> Iterator[Collector]:
    """Stub core + collector with the default config on free ports; yields the client."""
    raw = tmp / "raw.bin"
    stub_port, http_port, grpc_port, health_port = (free_port() for _ in range(4))
    ports = tmp / "ports.yaml"
    ports.write_text(
        f"extensions:\n  health_check:\n    endpoint: 127.0.0.1:{health_port}\n"
        "receivers:\n  otlp:\n    protocols:\n      grpc:\n"
        f"        endpoint: 127.0.0.1:{grpc_port}\n"
        f"      http:\n        endpoint: 127.0.0.1:{http_port}\n"
        + "processors:\n  usage:\n    settle: 1s\n    idle_timeout: 2s\n"
        + "service:\n  telemetry:\n    metrics:\n      level: none\n"
    )
    env = {
        **os.environ,
        "CTXFLOW_CORE_ENDPOINT": f"http://127.0.0.1:{stub_port}",
        "CTXFLOW_API_KEY": "tests-key",
    }
    files = [ROOT / "collector" / "config.gateway.yaml", ports]
    args = [arg for f in files for arg in ("--config", str(f))]
    started: list[subprocess.Popen[bytes]] = []
    log = tmp / "collector.log"
    try:
        started.append(
            subprocess.Popen(
                [sys.executable, str(STUB), str(stub_port), "--raw", str(raw)],
                stdout=subprocess.DEVNULL,
            )
        )
        wait_port(stub_port, started[-1])
        with log.open("wb") as log_fh:
            started.append(
                subprocess.Popen([str(binary), *args], env=env, stdout=log_fh, stderr=log_fh)
            )
        wait_port(http_port, started[-1], log)
        yield Collector(http_port, raw)
    finally:
        stop(started)


@pytest.fixture(scope="session")
def usage_collector(
    collector_binary: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Collector]:
    """Stub core + collector with the default config and short usage settle times."""
    with running_collector(collector_binary, tmp_path_factory.mktemp("usage-collector")) as client:
        yield client

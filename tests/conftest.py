"""Fixtures: the real collector binary behind a real OTLP/HTTP stub standing in for core."""

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from _support import COLLECTOR, HMAC_KEY, ROOT, STUB, Collector, free_port, stop, wait_port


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
def running_collector(
    binary: Path, tmp: Path, with_worker: bool, usage: bool = False
) -> Iterator[tuple[Collector, Path | None]]:
    """Stub core + collector (+ stub worker) on free ports; yields the client and the worker dump.

    With `with_worker` the content route (`config.worker.yaml`) is loaded and a second stub, the
    worker, receives that copy; its raw request bodies go to the returned file.
    """
    raw = tmp / "raw.bin"
    worker_raw = tmp / "worker-raw.bin"
    stub_port, worker_port, http_port, grpc_port, health_port = (free_port() for _ in range(5))
    ports = tmp / "ports.yaml"
    ports.write_text(
        f"extensions:\n  health_check:\n    endpoint: 127.0.0.1:{health_port}\n"
        "receivers:\n  otlp:\n    protocols:\n      grpc:\n"
        f"        endpoint: 127.0.0.1:{grpc_port}\n"
        f"      http:\n        endpoint: 127.0.0.1:{http_port}\n"
        + (
            "processors:\n  usage:\n    settle: 1s\n    idle_timeout: 2s\n"
            if usage
            else "processors:\n  usage:\n    enabled: false  # these tests are about custody\n"
        )
        + "service:\n  telemetry:\n    metrics:\n      level: none\n"
    )
    env = {
        **os.environ,
        "CTXFLOW_CORE_ENDPOINT": f"http://127.0.0.1:{stub_port}",
        "CTXFLOW_API_KEY": "tests-key",
        "CTXFLOW_HMAC_KEY": HMAC_KEY,
        "CTXFLOW_WORKER_ENDPOINT": f"http://127.0.0.1:{worker_port}",
    }
    config = ROOT / "collector"
    files = [config / "config.gateway.yaml", config / "generated" / "custody.yaml"]
    if with_worker:
        files.append(config / "config.worker.yaml")
    args = [arg for f in (*files, ports) for arg in ("--config", str(f))]
    started: list[subprocess.Popen[bytes]] = []
    log = tmp / "collector.log"
    try:
        for port, dump in [(stub_port, raw), *([(worker_port, worker_raw)] if with_worker else [])]:
            started.append(
                subprocess.Popen(
                    [sys.executable, str(STUB), str(port), "--raw", str(dump)],
                    stdout=subprocess.DEVNULL,
                )
            )
            wait_port(port, started[-1])
        with log.open("wb") as log_fh:
            started.append(
                subprocess.Popen([str(binary), *args], env=env, stdout=log_fh, stderr=log_fh)
            )
        wait_port(http_port, started[-1], log)
        yield Collector(http_port, raw), (worker_raw if with_worker else None)
    finally:
        stop(started)


@pytest.fixture(scope="session")
def collector(
    collector_binary: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Collector]:
    """Stub core + collector with the HMAC key, on free ports (no worker route)."""
    with running_collector(collector_binary, tmp_path_factory.mktemp("collector"), False) as (
        client,
        _,
    ):
        yield client


@pytest.fixture(scope="session")
def worker_route(
    collector_binary: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Collector, Path]]:
    """As `collector`, plus the content route to a stub worker; yields the worker's raw dump."""
    with running_collector(collector_binary, tmp_path_factory.mktemp("worker-route"), True) as (
        client,
        worker_raw,
    ):
        assert worker_raw is not None
        yield client, worker_raw


@pytest.fixture(scope="session")
def usage_collector(
    collector_binary: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Collector]:
    """As `collector`, with the usage processor on and short settle times."""
    with running_collector(
        collector_binary, tmp_path_factory.mktemp("usage-collector"), False, usage=True
    ) as (client, _):
        yield client

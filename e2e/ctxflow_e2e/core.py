"""The ctxflow core under test: a Docker Compose stack, its provisioning and its read API.

Everything goes through the public HTTP API. Errors name the method, the path and the status
only: a response body or a log line is never printed (the CI logs are public).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import quote

from ctxflow_e2e.jsonutil import JsonObject, JsonValue, arr, obj, parse, text
from ctxflow_e2e.secrets_mask import mask

HERE = Path(__file__).resolve().parent.parent
COMPOSE = HERE / "compose.yaml"
STATE = HERE / ".state" / "stack.json"
IMAGE_VARIABLE = "CTXFLOW_CORE_E2E_IMAGE"
DEFAULT_IMAGE = "ghcr.io/ctxflow-sh/ctxflow-core:staging"
_MAGIC_LINK = re.compile(r"http://localhost:\d+/api/auth/magic-link/verify\?[^\s\"\\]+")


class ApiError(RuntimeError):
    """A failed API call; the message has the method, the path and the status, never the body."""


@dataclass(frozen=True)
class Stack:
    """A running stack: the compose project, its generated secrets and what was provisioned."""

    project: str
    port: int
    compose_env: dict[str, str]
    service_key: str = ""
    ingest_key: str = ""
    environment_id: str = ""

    @property
    def base_url(self) -> str:
        """The core, as the browser-side auth sees it (it must equal the auth base URL)."""
        return f"http://localhost:{self.port}"

    @property
    def ingest_endpoint(self) -> str:
        """The OTLP/HTTP endpoint (an SDK appends `/v1/traces`)."""
        return f"http://127.0.0.1:{self.port}"

    def save(self) -> None:
        """Write the state (it holds secrets: mode 600, ignored by git)."""
        STATE.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(asdict(self)))

    @classmethod
    def load(cls) -> Stack | None:
        """The saved stack (its secrets masked again), or None."""
        if not STATE.exists():
            return None
        data = obj(parse(STATE.read_text()), "state")
        stack = cls(
            project=text(data["project"]),
            port=int(str(data["port"])),
            compose_env={k: text(v) for k, v in obj(data["compose_env"]).items()},
            service_key=text(data["service_key"]),
            ingest_key=text(data["ingest_key"]),
            environment_id=text(data["environment_id"]),
        )
        secret_values = [v for k, v in stack.compose_env.items() if k != "E2E_CORE_PORT"]
        for value in (*secret_values, stack.service_key, stack.ingest_key):
            if value:
                mask(value)
        return stack


def free_port() -> int:
    """A free TCP port on the loopback interface."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def compose(stack: Stack, *args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Run `docker compose` for the stack's project."""
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "-p", stack.project, *args],
        env={**os.environ, **stack.compose_env},
        capture_output=capture,
        text=True,
        check=False,
    )


def up() -> Stack:
    """Start postgres, the roles, the migrations and the core; wait until the core is healthy."""
    image = os.environ.get(IMAGE_VARIABLE) or DEFAULT_IMAGE
    port = free_port()
    env = {
        IMAGE_VARIABLE: image,
        "E2E_CORE_PORT": str(port),
        "E2E_DB_ADMIN_PASSWORD": mask(secrets.token_hex(16)),
        "E2E_DB_OWNER_PASSWORD": mask(secrets.token_hex(16)),
        "E2E_DB_APP_PASSWORD": mask(secrets.token_hex(16)),
        "E2E_AUTH_SECRET": mask(secrets.token_hex(32)),
    }
    stack = Stack(f"ctxflow-e2e-{secrets.token_hex(4)}", port, env)
    stack.save()  # so `down` can clean up even if the start fails
    done = compose(stack, "up", "-d", "--wait", "--quiet-pull", capture=True)
    if done.returncode != 0:
        print(done.stderr[-1500:])  # compose output: container states, no application log
        down()
        raise SystemExit("the core stack did not start")
    return stack


def down() -> None:
    """Remove the stack and its state, if there is one."""
    stack = Stack.load()
    if stack is None:
        return
    compose(stack, "down", "--volumes", "--remove-orphans", capture=True)
    STATE.unlink(missing_ok=True)


class Api:
    """JSON over HTTP with a bearer token or a session cookie."""

    def __init__(self, base_url: str) -> None:
        """A client for `base_url`; it keeps the cookies of the session."""
        self.base_url = base_url
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def call(
        self, method: str, path: str, body: JsonValue = None, token: str | None = None
    ) -> JsonValue:
        """One request; `Origin` is set (the auth endpoints need it)."""
        headers = {"Origin": self.base_url, "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method, headers=headers
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ApiError(f"{method} {path.split('?')[0]} -> HTTP {exc.code}") from None
        except OSError as exc:
            raise ApiError(f"{method} {path.split('?')[0]} -> {type(exc).__name__}") from None
        try:
            return parse(raw) if raw else None
        except ValueError:
            return None  # an HTML page, for example after a redirect to the app


def provision(stack: Stack) -> Stack:
    """Sign in, create an organization, a service key, a project and an ingest key."""
    api = Api(stack.base_url)
    suffix = secrets.token_hex(4)
    api.call(
        "POST",
        "/api/v1/auth/sign-in/magic-link",
        # Without this intent the link only signs in to an account that already exists.
        {"email": f"e2e-{suffix}@example.test", "callbackURL": "/", "intent": "signup"},
    )
    link = _wait_for_link(stack)
    api.call("GET", link.removeprefix(stack.base_url))
    api.call("POST", "/api/v1/auth/organization/create", {"name": "E2E", "slug": f"e2e-{suffix}"})
    key = obj(
        api.call("POST", "/api/v1/organization/service-keys", {"name": "e2e", "role": "admin"})
    )
    service_key = mask(text(key["secret"], "service key"))
    project = obj(api.call("POST", "/api/v1/projects", {"name": "e2e"}, service_key))
    project_id = text(project["id"], "project id")
    environments = api.call("GET", f"/api/v1/projects/{project_id}/environments", None, service_key)
    items = arr(environments if isinstance(environments, list) else obj(environments)["items"])
    environment_id = text(obj(items[0])["id"], "environment id")
    created = obj(
        api.call(
            "POST",
            f"/api/v1/projects/{project_id}/environments/{environment_id}/api-keys",
            {"name": "e2e"},
            service_key,
        )
    )
    ingest_key = mask(text(created["secret"], "ingest key"))
    return Stack(
        stack.project, stack.port, stack.compose_env, service_key, ingest_key, environment_id
    )


def _wait_for_link(stack: Stack) -> str:
    """The latest magic link in the core log (the log itself is never printed)."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        logs = compose(stack, "logs", "--no-color", "core", capture=True).stdout
        links = _MAGIC_LINK.findall(logs)
        if links:
            return mask(links[-1])
        time.sleep(0.5)
    raise ApiError("no magic link in the core log")


class Reader:
    """The read API of the environment, with the service key."""

    def __init__(self, stack: Stack) -> None:
        """A reader of the stack's provisioned environment."""
        self._api = Api(stack.base_url)
        self._token = stack.service_key
        self._env = f"/api/v1/environments/{stack.environment_id}"

    def get(self, path: str) -> JsonObject:
        """GET `path` under the environment and return the JSON object."""
        return obj(self._api.call("GET", self._env + path, None, self._token), path)

    @staticmethod
    def _window(since: str, until: str) -> str:
        """The query string of a time window, one page of up to 100 items."""
        return f"?from={quote(since)}&to={quote(until)}&limit=100"

    def conversations(self, since: str, until: str) -> list[JsonObject]:
        """The conversations seen in the window."""
        return [
            obj(i) for i in arr(self.get("/conversations" + self._window(since, until))["items"])
        ]

    def sources(self, since: str, until: str) -> list[JsonObject]:
        """The sources view (freshness, live chunks, deleted but still indexed) in the window."""
        window = self._window(since, until)
        rows: list[JsonObject] = []
        cursor = ""
        while True:
            page = self.get("/data/sources" + window + cursor)
            rows += [obj(i) for i in arr(page["items"])]
            if page.get("nextCursor") is None:
                return rows
            cursor = f"&cursor={quote(text(page['nextCursor'], 'cursor'))}"

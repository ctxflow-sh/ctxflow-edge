"""End-to-end runner: `python -m ctxflow_e2e up | down | test [scenario ...]`."""

from __future__ import annotations

import argparse
import secrets
import sys

from ctxflow_e2e import core, runner


def main() -> int:
    """Parse the command and run it; the exit code is 1 when a scenario failed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["up", "down", "test"])
    parser.add_argument("scenarios", nargs="*", help="scenario names (default: all)")
    args = parser.parse_args()
    if args.command == "down":
        core.down()
        return 0
    if args.command == "up":
        stack = core.Stack.load()
        if stack is not None:
            raise SystemExit("a stack is already up: run `down` first")
        core.provision(core.up()).save()
        return 0
    chosen = [runner.load(n) for n in args.scenarios or runner.names()]
    existing = core.Stack.load()
    stack = existing or core.provision(core.up())
    stack.save()
    try:
        packs = (
            runner.pack_js() if any("{" in p for s in chosen for c in s.setup for p in c) else {}
        )
        run_id = secrets.token_hex(4)
        results = [runner.run(stack, scenario, run_id, packs) for scenario in chosen]
    finally:
        if existing is None:
            core.down()
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

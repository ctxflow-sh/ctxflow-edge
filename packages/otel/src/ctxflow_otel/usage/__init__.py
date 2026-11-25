"""Usage (C5) in the SDK: score how much of the retrieved context the answer used.

The text never leaves the process: `UsageProcessor` reads it from the finished spans before the
custody exporter removes it, and emits ids and scores only.
"""

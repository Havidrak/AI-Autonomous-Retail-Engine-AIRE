"""Minimal in-process HTTP driver for tests and local benchmarks."""

import asyncio
import json


def post_json(app, payload, *, headers=(), chunks=None):
    body = json.dumps(payload, allow_nan=False).encode() if chunks is None else b""
    return asyncio.run(request(app, [body] if chunks is None else chunks, headers))


async def request(app, chunks, headers):
    messages = iter(chunks)
    remaining = len(chunks)
    events = []

    async def receive():
        nonlocal remaining
        if remaining:
            remaining -= 1
            return {"type": "http.request", "body": next(messages), "more_body": remaining > 0}
        return {"type": "http.disconnect"}

    async def send(message):
        events.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/api/forecast/analyze",
        "headers": [(b"content-type", b"application/json"), *headers],
        "query_string": b"", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
    }
    await app(scope, receive, send)
    start = next(event for event in events if event["type"] == "http.response.start")
    return start["status"], json.loads(b"".join(event.get("body", b"") for event in events))

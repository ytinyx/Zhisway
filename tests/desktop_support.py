import json
import time
from pathlib import Path

from zhisway.llm import ProviderError, StreamEvent, ToolCall, Usage


class ScriptedModel:
    name = model = "fixture"

    def __init__(self):
        self.requests = []

    async def aclose(self):
        pass

    async def stream(self, request):
        self.requests.append(request)
        messages = request.messages
        user = next(message for message in reversed(messages) if message.role == "user")
        results = messages[-1].tool_results
        if user.content == "empty":
            yield StreamEvent(done=True, finish_reason="stop")
        elif user.content == "truncated":
            yield StreamEvent(text="fragment", done=True, finish_reason="length")
        elif user.content == "error" or (results and user.content == "edit then error"):
            yield StreamEvent(err=ProviderError("protocol"))
        elif user.content.startswith("edit") and not results:
            yield StreamEvent(
                tool_calls=[
                    ToolCall(
                        f"write-{len(self.requests)}",
                        "write_file",
                        json.dumps(
                            {
                                "path": "created.txt",
                                "content": "fixture output",
                            }
                        ),
                    ),
                ],
                done=True,
                finish_reason="tool_calls",
            )
        else:
            yield StreamEvent(
                text="fixture result",
                done=True,
                finish_reason="stop",
                usage=Usage(4, 2),
            )


def configure(root: Path):
    folder = root / ".zhisway"
    folder.mkdir(exist_ok=True, parents=True)
    (folder / "config.yaml").write_text(
        "providers:\n  - name: fixture\n    protocol: openai\n    model: fixture\n    api_key: local-only-placeholder\n",
        encoding="utf-8",
    )


def poll(client, target, predicate, timeout=10):
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        response = client.get(target)
        response.raise_for_status()
        snapshot = response.json()
        if predicate(snapshot):
            return snapshot
        time.sleep(0.025)
    raise AssertionError(f"snapshot did not reach expected state: {snapshot}")


def register(client, root):
    response = client.post("/v1/workspaces", json={"path": str(root)})
    response.raise_for_status()
    return "/v1/workspaces/" + response.json()["id"] + "/sessions"


def new_session(client, sessions, draft="draft"):
    response = client.post(sessions, json={"request_id": draft})
    response.raise_for_status()
    return sessions + "/" + response.json()["id"]


def submit(client, session, text, ident="key", **options):
    response = client.post(
        session + "/runs",
        json={
            "text": text,
            "model_id": 0,
            "request_id": ident,
            **options,
        },
    )
    response.raise_for_status()
    return session + "/runs/" + response.json()["run_id"]

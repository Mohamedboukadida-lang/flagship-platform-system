"""A stand-in for an OpenAI-compatible model server, for the end-to-end tests (console/e2e),
so they need no model. Deterministic:

- `/embeddings`: the hashed-words vectors of `FakeEmbeddingClient`, 768 dimensions.
- `/chat/completions` with a JSON schema (an answer): the first sentence of the first source,
  cited to that source.
- `/chat/completions` without one (a query rewrite): the question as it was asked.

Run: `uv run python backend/tests/stub_models.py --port 11500`. It logs paths and counts only.
"""

import argparse
import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from lotse.llm.fake import FakeEmbeddingClient

_EMBED = FakeEmbeddingClient()
log = logging.getLogger("stub_models")
# The first source block of an answer prompt: "[S1] title > heading\ncontent" (rag.service).
_FIRST_SOURCE = re.compile(r"<sources>\n\[(S1)\] [^\n]*\n(.*?)(?:\n\n\[S2\] |\n</sources>)", re.S)
_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.S)
_SENTENCE = re.compile(r"[^.!?]*[.!?]")


def answer(user_content: str) -> dict[str, Any]:
    """The answer to an answer prompt: the first sentence of the first source, citing it.
    Without sources it declines, as a model should."""
    match = _FIRST_SOURCE.search(user_content)
    if match is None:
        return {"answerable": False, "sentences": []}
    label, content = match.groups()
    # Markdown headings are not sentences.
    prose = " ".join(line for line in content.splitlines() if not line.startswith("#"))
    first = _SENTENCE.match(prose.strip())
    text = (first.group(0) if first else prose).strip()[:600]
    return {"answerable": True, "sentences": [{"text": text, "citations": [label]}]}


def rewrite(user_content: str) -> str:
    match = _QUESTION.search(user_content)
    return match.group(1) if match else user_content.splitlines()[-1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass  # one line per request below, without content

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/embeddings"):
            texts = body["input"]
            data = [{"index": i, "embedding": _EMBED.vector(t)} for i, t in enumerate(texts)]
            reply: dict[str, Any] = {"data": data, "model": body["model"]}
            kind = f"embeddings texts={len(texts)}"
        elif self.path.endswith("/chat/completions"):
            user = body["messages"][-1]["content"]
            if "response_format" in body:
                content, kind = json.dumps(answer(user)), "answer"
            else:
                content, kind = rewrite(user), "rewrite"
            reply = {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": len(user) // 4, "completion_tokens": 20},
            }
        else:
            self.send_error(404)
            return
        raw = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        log.info("%s %s", self.path, kind)


def make_server(host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=11500)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = make_server(port=parser.parse_args().port)
    log.info("stub models on http://127.0.0.1:%d/v1", server.server_port)
    server.serve_forever()

"""Minimal client for a local Ollama server."""

import base64
import json
import urllib.error
import urllib.request


class OllamaError(Exception):
    pass


class Ollama:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        # Ignore proxy settings: this traffic must stay on this computer.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _open(self, path: str, body: dict | None, timeout: float):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self.url + path, data, {"Content-Type": "application/json"})
        try:
            return self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                detail = json.loads(detail)["error"]
            except (ValueError, KeyError, TypeError):
                pass
            raise OllamaError(f"Ollama: {detail}") from e
        except OSError as e:
            raise OllamaError(f"cannot reach Ollama at {self.url} (is it running?)") from e

    def _json(self, path: str, body: dict | None, timeout: float) -> dict:
        try:
            with self._open(path, body, timeout) as r:
                return json.load(r)
        except (OSError, ValueError) as e:
            raise OllamaError(f"bad reply from Ollama: {e}") from e

    def models(self) -> set[str]:
        """Installed models, both as 'name:latest' and as 'name'."""
        names = {m["name"] for m in self._json("/api/tags", None, 5).get("models", [])}
        return names | {n.removesuffix(":latest") for n in names}

    def embed(self, model: str, texts: list[str], query: bool = False) -> list[list[float]]:
        if "nomic-embed" in model:  # this family is trained with task prefixes
            prefix = "search_query: " if query else "search_document: "
            texts = [prefix + t for t in texts]
        reply = self._json("/api/embed", {"model": model, "input": texts, "truncate": True}, 300)
        vectors = reply.get("embeddings") or []
        if len(vectors) != len(texts):
            raise OllamaError("Ollama returned the wrong number of embeddings")
        return vectors

    def describe(self, model: str, png: bytes) -> str:
        reply = self._json("/api/generate", {
            "model": model,
            "prompt": "Describe what is shown on this computer screen in two or three sentences.",
            "images": [base64.b64encode(png).decode()],
            "stream": False,
            "options": {"temperature": 0, "num_predict": 200},
        }, 600)
        return reply.get("response", "").strip()

    def chat_json(self, model: str, system: str, user: str, schema: dict) -> dict:
        """One reply that follows a JSON schema."""
        reply = self._json("/api/chat", {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": schema,
            "stream": False,
            # Ollama's default context is small and it cuts longer prompts without an error.
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 800},
        }, 600)
        try:
            return json.loads(reply["message"]["content"])
        except (KeyError, TypeError, ValueError) as e:
            raise OllamaError("the model did not finish its answer") from e

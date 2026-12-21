"""bge-m3 embedding server — shim compatible OpenAI (/v1/embeddings).

Règles (README) : un texte par requête côté client (drift de batch), bge-m3
partout (identité d'index), dim 1024.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastembed import TextEmbedding

MODEL = "BAAI/bge-m3"
emb = TextEmbedding(MODEL, cache_dir="/models")


def reply(self, code, payload):
    out = json.dumps(payload).encode()
    self.send_response(code)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(out)))
    self.end_headers()
    self.wfile.write(out)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        reply(self, 200, {"data": [{"id": MODEL, "object": "model"}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        texts = body.get("input", [])
        texts = texts if isinstance(texts, list) else [texts]
        data = [
            {"object": "embedding", "index": i, "embedding": [float(x) for x in v]}
            for i, v in enumerate(emb.embed(texts))
        ]
        reply(self, 200, {"object": "list", "model": MODEL, "data": data})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8600), Handler).serve_forever()

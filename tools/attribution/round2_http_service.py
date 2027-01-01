"""Minimal Python HTTP comparison for the fixed instance benchmark."""
import argparse
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Lock
from time import perf_counter


def main():
    import cv2
    import numpy as np
    import onnxruntime as ort
    from tools.attribution import inference, memory
    from tools.onnx_export import common

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--ep", required=True)
    parser.add_argument("--n", required=True, type=int)
    args = parser.parse_args()
    path, providers = inference.session_config(args.models, args.n, args.ep)
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    session = inference.create_session(ort, path, providers, options)
    memory.trim_glibc()
    guard = Lock()

    def decode(payload, mode):
        image = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), mode)
        if image is None:
            raise ValueError("invalid image")
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if mode == cv2.IMREAD_COLOR else image

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, result):
            body = json.dumps(result, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.respond(200 if self.path == "/healthz" else 404, {"status": "ok"})

        def do_POST(self):
            if self.path != "/infer":
                self.respond(404, {"error": "unknown route"})
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 32 * 1024**2:
                    raise ValueError("invalid body length")
                mime = (f'Content-Type: {self.headers["Content-Type"]}\r\n\r\n'.encode()
                        + self.rfile.read(length))
                message = BytesParser(policy=policy.default).parsebytes(mime)
                fields = {name: [] for name in ("target", "refs", "masks")}
                for part in message.iter_parts():
                    fields[part.get_param("name", header="content-disposition")].append(
                        part.get_payload(decode=True))
                if [len(fields[name]) for name in fields] != [1, args.n, args.n]:
                    raise ValueError("wrong number of prompt images")
                target, = fields["target"]
                rgb = lambda value: decode(value, cv2.IMREAD_COLOR)
                with guard:
                    images = (rgb(target), list(map(rgb, fields["refs"])),
                              [decode(value, cv2.IMREAD_GRAYSCALE) for value in fields["masks"]])
                    start = perf_counter()
                    mask, _, _ = inference.predict(common, session, images)
                    elapsed = (perf_counter() - start) * 1000
                self.respond(200, {"mask": mask.ravel().tolist(), "shape": [1, *mask.shape],
                                   "class_id": [0], "inference_latency_ms": elapsed, "gpu_mem_mb": 0})
            except (KeyError, TypeError, ValueError):
                self.respond(400, {"error": "invalid benchmark request"})

    host, port = os.environ.get("SEGGPT_HTTP_BIND", "0.0.0.0:8888").rsplit(":", 1)
    ThreadingHTTPServer((host, int(port)), Handler).serve_forever()


if __name__ == "__main__":
    main()

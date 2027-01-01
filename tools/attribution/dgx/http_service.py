"""DGX 推論量測用 HTTP 服務。"""
import argparse
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Lock
from time import perf_counter


BODY_LIMIT = 32 * 1024**2


def parse(content_type, body, n):
    mime = f"Content-Type: {content_type}\r\n\r\n".encode() + body
    fields = {name: [] for name in ("target", "refs", "masks")}
    for part in BytesParser(policy=policy.default).parsebytes(mime).iter_parts():
        fields[part.get_param("name", header="content-disposition")].append(part.get_payload(decode=True))
    return checked(fields, n)


def parse_split(content_type, body, n):
    parser = BytesParser(policy=policy.default)
    boundary = parser.parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode()).get_boundary()
    if not boundary:
        raise ValueError("缺少 multipart 邊界")
    # 補齊首行的換行，讓每次搜尋都能直接比對固定前綴。
    body = b"\r\n" + body
    delimiter = re.compile(rb"\r\n--" + re.escape(boundary.encode()) + rb"(--)?[ \t]*(?:\r\n|\Z)")
    fields = {name: [] for name in ("target", "refs", "masks")}
    start = None
    for match in delimiter.finditer(body):
        if start is not None:
            end = body.find(b"\r\n\r\n", start, match.start())
            if end < 0:
                raise ValueError("缺少欄位標頭")
            headers = parser.parsebytes(body[start:end])
            name = headers.get_param("name", header="content-disposition")
            fields[name].append(body[end + 4:match.start()])
        if match[1]:
            return checked(fields, n)
        start = match.end()
    raise ValueError("缺少結束邊界")


def checked(fields, n):
    if [len(fields[name]) for name in fields] != [1, n, n]:
        raise ValueError("prompt 圖片數量不符")
    return fields["target"][0], fields["refs"], fields["masks"]


def server(port, n, infer, parse_body=parse):
    # 與 Rust 服務相同，同時只准入一筆推論，其餘立即回 429。
    admission = Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle_expect_100(self):
            # 由 do_POST 取得准入後才索取內容。
            return True

        def respond(self, status, result):
            body = result if isinstance(result, bytes) else json.dumps(result, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.respond(200 if self.path == "/healthz" else 404, {"status": "ok"})

        def do_POST(self):
            if self.path != "/infer":
                self.respond(404, {"error": "路由不存在"})
                return
            if not admission.acquire(blocking=False):
                self.close_connection = True
                self.respond(429, {"error": "服務忙碌，請稍後重試"})
                return
            try:
                if self.headers.get("Expect", "").lower() == "100-continue":
                    self.send_response_only(100)
                    self.end_headers()
                length = int(self.headers["Content-Length"])
                if not 0 < length <= BODY_LIMIT:
                    raise ValueError("請求長度超出限制")
                result = infer(*parse_body(self.headers["Content-Type"], self.rfile.read(length), n))
            except (KeyError, TypeError, ValueError):
                self.respond(400, {"error": "請求格式不符"})
                return
            finally:
                admission.release()
            self.respond(200, result)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    import ctypes
    import cv2
    import numpy as np
    import onnxruntime as ort
    from tools.attribution.jetson.worker import providers
    from tools.attribution.dgx import postprocess, preprocess
    from tools.onnx_export import common

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--ep", choices=("cuda", "tensorrt"), required=True)
    parser.add_argument("--n", required=True, type=int)
    parser.add_argument("--port", type=int, default=8888)
    parser.add_argument("--optimized", action="store_true", help="改用最佳化的前後處理與遮罩編碼")
    parser.add_argument("--split-multipart", action="store_true", help="依行首邊界切割 multipart 內容")
    args = parser.parse_args()
    selected = providers(args.ep, args.n)
    options = ort.SessionOptions()
    options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    session = ort.InferenceSession(str(args.model), sess_options=options, providers=selected)
    if session.get_providers()[0] != selected[0][0]:
        raise RuntimeError(f"預期 {selected[0][0]}，實際為 {session.get_providers()}")
    session.disable_fallback()
    trim = ctypes.CDLL(None).malloc_trim
    trim.argtypes = (ctypes.c_size_t,)
    trim(0)
    prepare, finish = common.inputs, common.postprocess
    if args.optimized:
        prepare, finish = preprocess.optimized(common, "preallocated"), postprocess.optimized(common)

    def decode(payload, mode):
        image = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), mode)
        if image is None:
            raise ValueError("無法解碼影像")
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if mode == cv2.IMREAD_COLOR else image

    def infer(target, refs, masks):
        target = decode(target, cv2.IMREAD_COLOR)
        refs = [decode(value, cv2.IMREAD_COLOR) for value in refs]
        masks = [decode(value, cv2.IMREAD_GRAYSCALE) for value in masks]
        start = perf_counter()
        prediction, = session.run(["pred"], prepare(target, refs, masks))
        mask = finish(prediction, target.shape)
        details = {"shape": [1, *mask.shape], "class_id": [0],
                   "inference_latency_ms": (perf_counter() - start) * 1000, "gpu_mem_mb": 0}
        if args.optimized:
            return b'{"mask":' + postprocess.encode(mask) + b"," + json.dumps(details, separators=(",", ":"))[1:].encode()
        return {"mask": mask.ravel().tolist(), **details}

    server(args.port, args.n, infer, parse_split if args.split_multipart else parse).serve_forever()


if __name__ == "__main__":
    main()

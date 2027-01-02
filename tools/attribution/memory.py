"""讓既有部署 RSS 取樣器觀察 Python 的首次推論。"""
import ctypes
import sys


def trim_glibc():
    trim = ctypes.CDLL(None).malloc_trim
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    trim(0)


def first_inference(load_session, infer, *, trim=trim_glibc, input_stream=None, output_stream=None):
    if input_stream is None:
        input_stream = sys.stdin
    if output_stream is None:
        output_stream = sys.stdout

    session = load_session()
    trim()
    print("IDLE", file=output_stream, flush=True)
    if input_stream.readline().strip() != "RUN":
        raise ValueError("RSS 取樣器未送出 RUN")
    print("INFER", file=output_stream, flush=True)
    infer(session)
    print("DONE", file=output_stream, flush=True)
    if input_stream.readline().strip() != "EXIT":
        raise ValueError("RSS 取樣器未送出 EXIT")

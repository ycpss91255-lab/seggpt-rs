"""以 ctypes 呼叫 Rust 使用的同一份 libonnxruntime.so，用來分離 ORT 核心檔案與語言的影響。"""

import ctypes
import os
import weakref
from ctypes import POINTER, byref, c_char_p, c_int, c_int64, c_size_t, c_void_p


API_VERSION = 24
# OrtApi 函式表只會往後增加，既有函式的位置固定。
API = {
    "EnableProfiling": 14, "SetSessionLogSeverityLevel": 22, "AllocatorFree": 76,
    "GetAllocatorWithDefaultOptions": 78, "SessionEndProfiling": 110,
    "GetTensorRTProviderOptionsAsString": 173, "GetCUDAProviderOptionsAsString": 207, "GetBuildInfoString": 254,
    "GetErrorMessage": 2, "CreateEnv": 3, "CreateSession": 7, "Run": 9, "CreateSessionOptions": 10,
    "CreateTensorWithDataAsOrtValue": 49, "GetTensorMutableData": 51, "CreateCpuMemoryInfo": 69,
    "ReleaseStatus": 93, "ReleaseValue": 96, "AddSessionConfigEntry": 130,
    "AppendTensorRT": 170, "CreateTensorRTOptions": 171, "UpdateTensorRTOptions": 172,
    "AppendCUDA": 204, "CreateCUDAOptions": 205, "UpdateCUDAOptions": 206,
}
OUTPUT_SHAPE = (1, 3, 448, 448)


def pairs(options):
    strings = c_char_p * len(options)
    return (strings(*(key.encode() for key in options)),
            strings(*(value.encode() for value in options.values())), len(options))


def check(function, status):
    if status:
        message = ctypes.string_at(function(API["GetErrorMessage"], c_void_p)(status)).decode()
        function(API["ReleaseStatus"], None)(status)
        raise RuntimeError(message)


class Session:
    """只實作量測所需的 CUDA／TensorRT session，輸入輸出與 InferenceSession 相同。"""

    def __init__(self, model, providers):
        library = ctypes.CDLL(os.environ["ORT_DYLIB_PATH"])
        library.OrtGetApiBase.restype = POINTER(c_void_p)
        get_api = ctypes.CFUNCTYPE(c_void_p, ctypes.c_uint32)(library.OrtGetApiBase()[0])
        self.table = ctypes.cast(get_api(API_VERSION), POINTER(c_void_p))
        self.functions = {}
        self.environment, self.options, self.memory, self.session = (c_void_p() for _ in range(4))
        self.call("CreateEnv", c_int(2), b"capi", byref(self.environment))
        self.call("CreateSessionOptions", byref(self.options))
        self.call("AddSessionConfigEntry", self.options, b"session.disable_cpu_ep_fallback", b"1")
        self.audit = {"core": "libonnxruntime"}
        auditing = os.getenv("I48_AUDIT")
        self.profile = os.getenv("I35_PROFILE")
        if auditing:
            self.call("SetSessionLogSeverityLevel", self.options, c_int(1))
            build = self.function(API["GetBuildInfoString"], c_char_p)()
            self.audit.update(build_info=build.decode() if build else "無法讀取", provider_options={})
        if self.profile:
            self.call("EnableProfiling", self.options, os.fsencode(self.profile))
        for provider, settings in providers:
            name = {"CUDAExecutionProvider": "CUDA", "TensorrtExecutionProvider": "TensorRT"}[provider]
            values = c_void_p()
            self.call(f"Create{name}Options", byref(values))
            self.call(f"Update{name}Options", values, *pairs(settings)[:2], c_size_t(len(settings)))
            if auditing:
                self.audit["provider_options"][provider] = self.provider_options(name, values)
            self.call(f"Append{name}", self.options, values)
        self.call("CreateSession", self.environment, os.fsencode(model), self.options, byref(self.session))
        # OrtArenaAllocator、OrtMemTypeDefault。
        self.call("CreateCpuMemoryInfo", c_int(1), c_int(0), byref(self.memory))

    def allocated_string(self, name, value):
        allocator, text = c_void_p(), c_void_p()
        self.call("GetAllocatorWithDefaultOptions", byref(allocator))
        self.call(name, value, allocator, byref(text))
        if not text:
            raise RuntimeError("ORT 未回傳字串")
        try:
            return ctypes.string_at(text).decode()
        finally:
            self.call("AllocatorFree", allocator, text)

    def provider_options(self, name, values):
        try:
            text = self.allocated_string(f"Get{name}ProviderOptionsAsString", values)
        except (RuntimeError, UnicodeError) as error:
            return {"unavailable": str(error)}
        options = dict(pair.split("=", 1) for pair in text.split(";") if "=" in pair)
        return options or {"unavailable": "ORT 未回傳選項"}

    def finish(self):
        if self.profile:
            self.allocated_string("SessionEndProfiling", self.session)

    def function(self, index, result=c_void_p):
        if index not in self.functions:
            value = ctypes.CFUNCTYPE(result)(self.table[index])
            value.argtypes = None
            self.functions[index] = value
        return self.functions[index]

    def call(self, name, *arguments):
        check(self.function, self.function(API[name])(*arguments))

    def run(self, inputs):
        import numpy as np

        names = (c_char_p * len(inputs))(*(name.encode() for name in inputs))
        values = (c_void_p * len(inputs))()
        output = c_void_p()
        try:
            for index, array in enumerate(inputs.values()):
                shape = (c_int64 * array.ndim)(*array.shape)
                self.call("CreateTensorWithDataAsOrtValue", self.memory, c_void_p(array.ctypes.data),
                          c_size_t(array.nbytes), shape, c_size_t(array.ndim), c_int(1),
                          byref(values, index * ctypes.sizeof(c_void_p)))
            self.call("Run", self.session, None, names, values, c_size_t(len(inputs)),
                      (c_char_p * 1)(b"pred"), c_size_t(1), byref(output))
            data = c_void_p()
            self.call("GetTensorMutableData", output, byref(data))
            buffer = (ctypes.c_float * int(np.prod(OUTPUT_SHAPE))).from_address(data.value)
            # 切片也持有底層緩衝區，最後一個檢視消失後才能釋放輸出。
            weakref.finalize(buffer, self.release, output)
            output = None
            return np.frombuffer(buffer, dtype=np.float32).reshape(OUTPUT_SHAPE)
        finally:
            for value in values:
                if value:
                    self.release(c_void_p(value))
            if output:
                self.release(output)

    def release(self, value):
        self.function(API["ReleaseValue"], None)(value)

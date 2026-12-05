#!/usr/bin/env bats

@test "runtime launches the Rust HTTP binary as a non-root user" {
    [ "$(id -u)" -ne 0 ]
    run /usr/local/lib/base/entrypoint.sh seggpt-http --help
    [ "$status" -eq 0 ]
    [[ "$output" == *'seggpt-http'*MODEL_DIR* ]]
}

@test "runtime contains native libraries and resolves the HTTP binary dependencies" {
    [ -f "$ORT_DYLIB_PATH" ]
    [ -f /opt/seggpt/cuda/libcudnn.so.9 ]
    [ -f /opt/seggpt/trt/libnvinfer.so.10 ]
    run ldd /usr/local/bin/seggpt-http
    [ "$status" -eq 0 ]
    [[ "$output" != *'not found'* ]]
}

#!/usr/bin/env bats

@test "devel image exposes the Rust HTTP command" {
    run /usr/local/lib/base/entrypoint.sh seggpt-http --help
    [ "$status" -eq 0 ]
    [[ "$output" == *'seggpt-http'*MODEL_DIR* ]]
}

teardown() {
    if [[ -n ${server_pid:-} ]]; then
        kill -KILL "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
}

start_server() {
    export SEGGPT_HTTP_BIND=127.0.0.1:8888
    env --default-signal=INT,TERM seggpt-http --ep cpu /opt/seggpt-src/tests/fixtures/synthetic 3>&- &
    server_pid=$!
}

assert_clean_exit() {
    local signal=$1 exit_code=0
    kill -s "$signal" "$server_pid"
    if ! timeout 2s tail --pid="$server_pid" -s 0.01 -f /dev/null; then
        echo "seggpt-http did not exit within 2 seconds of $signal"
        return 1
    fi
    wait "$server_pid" || exit_code=$?
    unset server_pid
    echo "seggpt-http exit code after $signal: $exit_code"
    [ "$exit_code" -eq 0 ]
}

assert_http_shutdown() {
    local signal=$1 health
    export ORT_DYLIB_PATH=/native/ort/libonnxruntime.so.1.31.1
    start_server

    health=$(curl -fsS --noproxy '*' --max-time 2 --retry 10 --retry-delay 1 --retry-connrefused \
        "http://$SEGGPT_HTTP_BIND/healthz")
    [ "$health" = '{"status":"ok"}' ]
    echo "/healthz returned $health, sending $signal to PID $server_pid"
    assert_clean_exit "$signal"
}

server_has_open() {
    local descriptor
    for descriptor in "/proc/$server_pid/fd/"*; do
        [[ $(readlink "$descriptor") != "$1" ]] || return 0
    done
    return 1
}

assert_loading_shutdown() {
    local signal=$1 holder attempt
    export ORT_DYLIB_PATH="$BATS_TEST_TMPDIR/libonnxruntime.so"
    mkfifo "$ORT_DYLIB_PATH"
    exec {holder}<>"$ORT_DYLIB_PATH"
    start_server {holder}>&-

    for ((attempt = 0; attempt < 500; attempt++)); do
        ! server_has_open "$ORT_DYLIB_PATH" || break
        sleep 0.02
    done
    server_has_open "$ORT_DYLIB_PATH"
    echo "PID $server_pid is blocked loading ONNX Runtime, sending $signal"
    assert_clean_exit "$signal"
}

@test "seggpt-http exits successfully within 2 seconds of SIGTERM" {
    assert_http_shutdown SIGTERM
}

@test "seggpt-http exits successfully within 2 seconds of SIGINT" {
    assert_http_shutdown SIGINT
}

@test "seggpt-http exits successfully within 2 seconds of SIGTERM while loading" {
    assert_loading_shutdown SIGTERM
}

@test "seggpt-http exits successfully within 2 seconds of SIGINT while loading" {
    assert_loading_shutdown SIGINT
}

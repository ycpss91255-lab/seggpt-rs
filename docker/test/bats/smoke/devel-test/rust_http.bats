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

assert_http_shutdown() {
    local signal=$1 health exit_code=0
    export ORT_DYLIB_PATH=/native/ort/libonnxruntime.so.1.31.1
    export SEGGPT_HTTP_BIND=127.0.0.1:8888
    env --default-signal=INT,TERM seggpt-http --ep cpu /opt/seggpt-src/tests/fixtures/synthetic 3>&- &
    server_pid=$!

    health=$(curl -fsS --noproxy '*' --max-time 2 --retry 10 --retry-delay 1 --retry-connrefused \
        "http://$SEGGPT_HTTP_BIND/healthz")
    [ "$health" = '{"status":"ok"}' ]
    echo "/healthz returned $health, sending $signal to PID $server_pid"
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

@test "seggpt-http exits successfully within 2 seconds of SIGTERM" {
    assert_http_shutdown SIGTERM
}

@test "seggpt-http exits successfully within 2 seconds of SIGINT" {
    assert_http_shutdown SIGINT
}

#!/usr/bin/env bats

@test "devel image exposes the Rust HTTP command" {
    run /usr/local/lib/base/entrypoint.sh seggpt-http --help
    [ "$status" -eq 0 ]
    [[ "$output" == *'seggpt-http'*MODEL_DIR* ]]
}

variable "I31_BAKE_REPO" {
  default = "."
}

variable "I31_BAKE_DOCKERFILE" {
  default = "Dockerfile"
}

group "default" {
  targets = ["rust", "python", "cli"]
}

target "_deployment" {
  context    = "${I31_BAKE_REPO}/docker"
  dockerfile = I31_BAKE_DOCKERFILE
  contexts = {
    rust_src        = "${I31_BAKE_REPO}/rust"
    attribution_src = I31_BAKE_REPO
  }
  args = {
    CARGO_BUILD_JOBS = "12"
  }
  labels = {
    "seggpt.local" = "i31"
  }
}

target "rust" {
  inherits = ["_deployment"]
  target   = "runtime"
  tags     = ["seggpt-local-i31:rust"]
}

target "python" {
  inherits = ["_deployment"]
  target   = "attribution-python"
  tags     = ["seggpt-local-i31:python"]
}

target "cli" {
  inherits = ["_deployment"]
  target   = "attribution-cli"
  tags     = ["seggpt-local-i31:cli"]
}

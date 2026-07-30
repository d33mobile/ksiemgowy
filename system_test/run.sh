#!/usr/bin/env bash
#
# Entry point of the ksiemgowy system test; invoked by `make system-test`.
# See system_test/README.md for what it does and how to debug it.
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${HERE}/.." && pwd)"
BASE_IMAGE="ksiemgowy-systemtest-base"

BUILD_CTX=""

cleanup() {
    local status=$?
    if [ -n "${BUILD_CTX}" ] && [ -d "${BUILD_CTX}" ]; then
        rm -rf "${BUILD_CTX}"
    fi
    return "${status}"
}
trap cleanup EXIT

# Builds the image the daemon under test runs from, straight out of the
# repository's own production Dockerfile.
#
# That Dockerfile ends with `ADD ./config.yaml /etc/ksiemgowy/config.yaml`,
# but config.yaml is gitignored and absent from a fresh checkout, so a plain
# `docker build .` in the repository root fails. Rather than touching the
# repository (adding a config, a .dockerignore or a second Dockerfile), we
# assemble a throwaway build context containing only what the Dockerfile needs
# plus a placeholder config. The real config is bind-mounted at runtime.
build_base_image() {
    BUILD_CTX="$(mktemp -d)"
    cp "${REPO_ROOT}/Dockerfile" "${BUILD_CTX}/Dockerfile"
    cp "${REPO_ROOT}/requirements.txt" "${BUILD_CTX}/requirements.txt"
    cp -r "${REPO_ROOT}/ksiemgowy" "${BUILD_CTX}/ksiemgowy"
    find "${BUILD_CTX}/ksiemgowy" \
        \( -name '__pycache__' -o -name '.mypy_cache' \) -prune -exec rm -rf {} +
    cat >"${BUILD_CTX}/config.yaml" <<'EOF'
# Placeholder baked into the image so that the production Dockerfile builds.
# The system test bind-mounts the generated config over this file at runtime.
EOF
    docker build -t "${BASE_IMAGE}" "${BUILD_CTX}"
}

main() {
    build_base_image
    echo "Base image ${BASE_IMAGE}: $(docker image inspect -f '{{.Id}}' "${BASE_IMAGE}")"
}

main "$@"

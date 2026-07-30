#!/usr/bin/env bash
#
# Entry point of the ksiemgowy system test; invoked by `make system-test`.
# See system_test/README.md for what it does and how to debug it.
#
# Brings up the throwaway environment (PostgreSQL, dovecot+postfix, a
# git-over-SSH remote and a carbon endpoint), starts the real ksiemgowyd
# against it, waits until the daemon has completed a full pass, and tears
# everything down again. The exit code is the test result.
#
# Environment:
#   KEEP_UP=1   leave the stack running after the test instead of tearing it
#               down, so that a human can poke at it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

COMPOSE=(docker compose --project-directory "${HERE}"
         -f "${HERE}/docker-compose.yml")

# Everything the daemon talks to. Brought up first and waited for, so that the
# daemon's very first pass already finds a complete environment.
DEPENDENCIES=(postgres mail gitserver graphite)
# The service under test.
SUT=ksiemgowyd

# homepage_updater logs this once per completed pass, after check_for_updates
# has run, so counting it counts full cycles of the daemon.
PASS_MARKER="maybe_update_dues: done"

# Seconds. Generous enough for a cold start on a loaded machine, short enough
# that a wedged run does not hang a CI job forever.
HEALTH_TIMEOUT=180
PASS_TIMEOUT=180
POLL_INTERVAL=1

log() {
    echo "run.sh: $*"
}

fail() {
    echo "run.sh: $*" >&2
    return 1
}

# Dumps everything that could explain a failure, then tears the stack down
# unless the caller asked to keep it.
cleanup() {
    local status=$?
    set +e
    if [ "${status}" -ne 0 ]; then
        echo >&2
        echo "run.sh: FAILED (exit ${status}); dumping the whole stack" >&2
        echo "run.sh: ---- docker compose ps ----" >&2
        "${COMPOSE[@]}" ps -a >&2
        echo "run.sh: ---- docker compose logs ----" >&2
        "${COMPOSE[@]}" logs --no-color --timestamps >&2
    fi
    if [ "${KEEP_UP:-0}" = "1" ]; then
        echo "run.sh: KEEP_UP=1, leaving the stack up. Poke at it with:" >&2
        echo "run.sh:   docker compose -f ${HERE}/docker-compose.yml ps" >&2
        echo "run.sh: and tear it down with: make system-test-clean" >&2
    else
        "${COMPOSE[@]}" down -v --remove-orphans
    fi
    exit "${status}"
}
trap cleanup EXIT

# Regenerates .tmp/: deploy key, TLS material, mail fixtures, config.yaml,
# expected.json and secrets.env. Recreated from scratch every run, so the
# fixtures always carry today's date.
prepare_env() {
    log "regenerating .tmp"
    python3 "${HERE}/tools/prepare_env.py"
}

# --profile tests, because the tests service sits in that profile so that a
# stray `docker compose up` cannot start it - and a service in an inactive
# profile is invisible to `build` as well. `run` enables it by itself.
build_images() {
    log "building images"
    "${COMPOSE[@]}" --profile tests build
}

# The state docker reports for a service's container: "running", "exited", ...
# Empty if the container does not exist (yet).
container_state() {
    "${COMPOSE[@]}" ps -a --format '{{.Service}} {{.State}}' \
        | awk -v service="$1" '$1 == service { print $2 }'
}

# "healthy" / "unhealthy" / "starting", or empty when there is no container or
# no healthcheck.
container_health() {
    "${COMPOSE[@]}" ps -a --format '{{.Service}} {{.Health}}' \
        | awk -v service="$1" '$1 == service { print $2 }'
}

start_dependencies() {
    log "starting ${DEPENDENCIES[*]}"
    "${COMPOSE[@]}" up -d "${DEPENDENCIES[@]}"
}

# Polls until every dependency reports healthy. docker compose would do this
# for us via depends_on when the daemon starts, but doing it here means a
# service that never comes up is reported as such, instead of showing up as a
# mysteriously missing daemon.
wait_for_healthy() {
    local deadline service health pending
    deadline=$(($(date +%s) + HEALTH_TIMEOUT))
    while :; do
        pending=""
        for service in "${DEPENDENCIES[@]}"; do
            health="$(container_health "${service}")"
            if [ "${health}" != "healthy" ]; then
                pending="${pending} ${service}=${health:-absent}"
            fi
        done
        if [ -z "${pending}" ]; then
            log "all dependencies healthy: ${DEPENDENCIES[*]}"
            return 0
        fi
        if [ "$(date +%s)" -ge "${deadline}" ]; then
            fail "timed out after ${HEALTH_TIMEOUT}s waiting for:${pending}"
        fi
        sleep "${POLL_INTERVAL}"
    done
}

start_sut() {
    log "starting ${SUT}"
    "${COMPOSE[@]}" up -d "${SUT}"
}

# The test's sync primitive: block until the daemon has completed at least N
# passes. Gives up early - and loudly - if the daemon died in the meantime,
# because then no further pass is ever coming.
wait_for_pass() {
    local wanted="$1"
    local deadline seen state
    deadline=$(($(date +%s) + PASS_TIMEOUT))
    log "waiting for ${wanted} completed pass(es) of ${SUT}"
    while :; do
        seen="$("${COMPOSE[@]}" logs --no-color "${SUT}" 2>/dev/null \
                | grep -c -- "${PASS_MARKER}" || true)"
        if [ "${seen}" -ge "${wanted}" ]; then
            log "${SUT} completed ${seen} pass(es)"
            return 0
        fi
        state="$(container_state "${SUT}")"
        case "${state}" in
        exited | dead)
            fail "${SUT} ${state} after ${seen}/${wanted} pass(es)"
            ;;
        esac
        if [ "$(date +%s)" -ge "${deadline}" ]; then
            fail "timed out after ${PASS_TIMEOUT}s waiting for" \
                 "${wanted} pass(es) of ${SUT}, saw ${seen}"
        fi
        sleep "${POLL_INTERVAL}"
    done
}

# The assertions themselves: a one-shot pytest container on the same network,
# looking at the very services the daemon has just been talking to. `run --rm`
# so that nothing of it survives the run, and no `-T`/detach games: pytest's
# output is the test report and belongs on this script's stdout. The exit code
# is propagated by `set -e`, which sends us into the EXIT trap that dumps the
# logs and tears the stack down.
run_phase() {
    local phase="$1"
    log "running ${phase}"
    "${COMPOSE[@]}" run --rm tests pytest -v "tests/${phase}"
}

run_assertions() {
    wait_for_pass 1
    run_phase test_first_pass.py
}

main() {
    prepare_env
    build_images
    start_dependencies
    wait_for_healthy
    start_sut
    run_assertions
    log "PASSED"
}

main "$@"

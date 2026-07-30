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
#   KEEP_UP=1        leave the stack running after the test instead of tearing
#                    it down, so that a human can poke at it.
#   HEALTH_TIMEOUT   seconds to wait for the dependencies to report healthy.
#   PASS_TIMEOUT     seconds to wait for a pass of the daemon (or, in phase 4,
#                    for it to die).
#   KSIEMGOWY_POLL_TIMEOUT_S
#                    seconds a single assertion waits for something the daemon
#                    does asynchronously; forwarded into the tests container by
#                    docker-compose.yml and consumed by tests/conftest.py.
# The three timeouts default to the values below and every one of them - the
# effective value and the default - is logged at startup.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

COMPOSE=(docker compose --project-directory "${HERE}"
         -f "${HERE}/docker-compose.yml")

# Where run.sh leaves the evidence phase 4 cannot collect itself; created by
# prepare_env.py and bind-mounted into the tests container read-only.
PHASE4_DIR="${HERE}/.tmp/phase4"

# The other direction: where a phase leaves a value it observed for a later
# phase, which is a container of its own and remembers nothing. Also created by
# prepare_env.py, and the one mount the tests container may write to.
OBSERVATIONS_DIR="${HERE}/.tmp/observations"

# Everything the daemon talks to. Brought up first and waited for, so that the
# daemon's very first pass already finds a complete environment.
DEPENDENCIES=(postgres mail gitserver graphite)
# The service under test.
SUT=ksiemgowyd

# homepage_updater logs this once per completed pass, after check_for_updates
# has run, so counting it counts full cycles of the daemon.
PASS_MARKER="maybe_update_dues: done"

# Seconds. Generous enough for a cold start on a loaded machine, short enough
# that a wedged run does not hang a CI job forever. Overridable from the
# environment - a slower machine may need more, and deliberately breaking
# something is much quicker to watch with less; log_timeouts() prints what is
# actually in force.
DEFAULT_HEALTH_TIMEOUT=180
DEFAULT_PASS_TIMEOUT=180
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-${DEFAULT_HEALTH_TIMEOUT}}"
PASS_TIMEOUT="${PASS_TIMEOUT:-${DEFAULT_PASS_TIMEOUT}}"
POLL_INTERVAL=1

# Forwarded into the tests container by docker-compose.yml, which needs it in
# the environment rather than merely in this shell. Empty unless the caller
# set it; tests/conftest.py then applies its own default, which it reports in
# pytest's header.
export KSIEMGOWY_POLL_TIMEOUT_S="${KSIEMGOWY_POLL_TIMEOUT_S:-}"

log() {
    echo "run.sh: $*"
}

# Separates the phases in the output, which is otherwise a long wall of pytest
# and docker compose noise.
banner() {
    echo
    echo "run.sh: =================================================="
    echo "run.sh: $*"
    echo "run.sh: =================================================="
}

fail() {
    echo "run.sh: $*" >&2
    return 1
}

# A timeout that was quietly overridden turns a report into a riddle: "timed
# out after 5s" reads like a broken stack unless the log also says that 5 s is
# what this run asked for. So every knob is printed with its default, whether
# or not it was touched.
log_timeouts() {
    log "HEALTH_TIMEOUT=${HEALTH_TIMEOUT}s" \
        "(default ${DEFAULT_HEALTH_TIMEOUT}s)"
    log "PASS_TIMEOUT=${PASS_TIMEOUT}s (default ${DEFAULT_PASS_TIMEOUT}s)"
    log "KSIEMGOWY_POLL_TIMEOUT_S=${KSIEMGOWY_POLL_TIMEOUT_S:-<unset>}" \
        "(unset means tests/conftest.py's own default, which it prints in" \
        "pytest's header)"
}

# Set by the INT/TERM handler. A stack the operator killed on purpose still has
# to be torn down, but dumping several thousand lines of logs at someone who
# just pressed Ctrl-C is not helpful, so the dump is suppressed in that case.
INTERRUPTED=0

# Dumps everything that could explain a failure, then tears the stack down
# unless the caller asked to keep it.
#
# Note what does *not* end up here: phase 4 deliberately kills the daemon (see
# tests/test_expense.py), so on a run where every phase behaved as expected the
# stack is torn down with a dead ksiemgowyd container and no dump at all. The
# dump is keyed on this script's exit status, never on the state of a
# container.
cleanup() {
    local status=$?
    set +e
    if [ "${status}" -ne 0 ] && [ "${INTERRUPTED}" -eq 0 ]; then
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

# Ctrl-C must not leave half a dozen containers, a volume and a network behind.
# Exiting from the handler is what gets the EXIT trap - and with it the
# teardown - to run; 130 is the conventional status for "killed by SIGINT".
on_interrupt() {
    INTERRUPTED=1
    echo >&2
    echo "run.sh: interrupted, tearing the stack down" >&2
    exit 130
}

# Two concurrent runs would share one compose project name, one set of
# container names and one .tmp directory, and the second one's prepare_env.py
# would pull the first one's credentials, fixtures and deploy key out from
# under its running containers. Reusing an existing stack is therefore not on
# offer either: its containers already have the *previous* run's generated
# environment mounted, so it could only ever produce a confusing result.
#
# Called before the EXIT trap is installed, so that refusing to run can never
# tear down the stack that is already there.
ensure_no_stack_is_running() {
    local existing
    existing="$("${COMPOSE[@]}" ps -a --format '{{.Service}}' | sort | tr \
                '\n' ' ')"
    existing="${existing% }"
    if [ -n "${existing}" ]; then
        echo "run.sh: refusing to start." >&2
        echo "run.sh: The compose project already has containers:" >&2
        echo "run.sh:   ${existing}" >&2
        echo "run.sh: Either another run is in progress, or a previous" >&2
        echo "run.sh: KEEP_UP=1 run is still up. Nothing was touched." >&2
        echo "run.sh: Tear it down with 'make system-test-clean' first." >&2
        return 1
    fi
}

# Regenerates .tmp/: deploy key, TLS material, mail fixtures, config.yaml,
# expected.json and secrets.env. Recreated from scratch every run, so the
# fixtures always carry today's date.
prepare_env() {
    log "regenerating .tmp"
    python3 "${HERE}/tools/prepare_env.py"
}

# secrets.env is generated to be readable by both a POSIX shell and docker
# compose's env_file, so the endpoints it defines have exactly one source.
# Sourced after prepare_env(), which writes it.
load_secrets() {
    # shellcheck source=/dev/null
    . "${HERE}/.tmp/secrets.env"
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
# Any further arguments are passed to `docker compose run` (before the service
# name), which is how a phase gets told something only this script knows.
run_phase() {
    local phase="$1"
    shift
    log "running ${phase}"
    "${COMPOSE[@]}" run --rm "$@" tests pytest -v "tests/${phase}"
}

# Phase 4's variant of wait_for_pass: here an exited daemon is not an
# infrastructure failure but the very outcome under examination.
#
# The daemon is fed an outgoing transfer, which ksiemgowy cannot currently book
# at all - models.KsiemgowyDB.add_expense() dies on SQLAlchemy 2.0 (see
# tests/test_expense.py). So exactly one of two things must happen: either the
# daemon completes another pass, which would mean the defect has been fixed
# since, or it dies, which is today's reality. Both are reported and both let
# the phase run; only neither happening within the timeout is an error, because
# that means the stack, not the application, is broken.
wait_for_pass_or_exit() {
    local wanted="$1"
    local deadline seen state
    deadline=$(($(date +%s) + PASS_TIMEOUT))
    log "waiting for ${SUT} to complete ${wanted} pass(es) or to exit"
    while :; do
        seen="$("${COMPOSE[@]}" logs --no-color "${SUT}" 2>/dev/null \
                | grep -c -- "${PASS_MARKER}" || true)"
        if [ "${seen}" -ge "${wanted}" ]; then
            log "${SUT} completed ${seen} pass(es) and is still alive;" \
                "the expense apparently got booked - phase 4 will say so"
            return 0
        fi
        state="$(container_state "${SUT}")"
        case "${state}" in
        exited | dead)
            log "${SUT} ${state} after ${seen}/${wanted} pass(es);" \
                "that is the expected outcome here, phase 4 inspects it"
            return 0
            ;;
        esac
        if [ "$(date +%s)" -ge "${deadline}" ]; then
            fail "timed out after ${PASS_TIMEOUT}s: ${SUT} neither completed" \
                 "${wanted} pass(es) (saw ${seen}) nor exited. That is a" \
                 "broken environment, not the defect phase 4 looks for."
        fi
        sleep "${POLL_INTERVAL}"
    done
}

# Injects an extra mBank notification into the mailbox of the running stack,
# straight into the maildir. Not over SMTP: this simulates the bank sending
# mail, and the bank does not authenticate to our postfix.
deliver_fixture() {
    log "delivering $1 into the test mailbox"
    "${COMPOSE[@]}" exec -T mail deliver-fixture.sh "$1"
}

# Hands phase 4 the two things it cannot look up itself: what state the daemon's
# container ended in, and what the daemon said on its way out. The tests
# container has no docker socket on purpose, so the evidence is passed as files
# through a read-only bind mount.
capture_daemon_evidence() {
    log "capturing ${SUT}'s final state and log for phase 4"
    mkdir -p "${PHASE4_DIR}"
    "${COMPOSE[@]}" ps -a --format json "${SUT}" \
        > "${PHASE4_DIR}/daemon-ps.json"
    "${COMPOSE[@]}" logs --no-color --no-log-prefix "${SUT}" \
        > "${PHASE4_DIR}/daemon.log"
}

# Reads back a value the phase that has just run recorded for a later one (see
# tests/conftest.py's record_observation). Empty or missing is a hard error:
# passing an empty string on would turn a later phase's assertion into a
# comparison against nothing at all.
read_observation() {
    local name="$1" path
    path="${OBSERVATIONS_DIR}/${name}"
    if [ ! -s "${path}" ]; then
        fail "expected ${path} to have been written by the phase that just" \
             "ran; without it the next phase has nothing to compare against"
    fi
    cat "${path}"
}

restart_sut() {
    log "restarting ${SUT}"
    "${COMPOSE[@]}" restart "${SUT}"
}

# The commit the bare repository's HEAD points at, read on the git server
# itself rather than through a clone. The repository is owned by the git user
# and this runs as root, hence safe.directory.
git_head() {
    "${COMPOSE[@]}" exec -T gitserver git \
        -c "safe.directory=${KSIEMGOWY_GIT_REPO_PATH}" \
        -C "${KSIEMGOWY_GIT_REPO_PATH}" rev-parse HEAD | tr -d '\r\n'
}

# Runs the overdue notifier the way nothing else can: __main__.main only
# schedules it, once every 77 hours. The script runs inside the daemon's own
# container - the only one with the application installed - and calls the real
# ksiemgowy.overdues.notify_about_overdues against the real config, database
# and SMTP server. Its exit code is the phase's.
trigger_overdues() {
    log "$1"
    # PYTHONPATH=/ because the production Dockerfile installs the package as
    # /ksiemgowy and relies on the interpreter's working directory to find it
    # (`python -m ksiemgowy`). A script started by path puts its own directory
    # on sys.path instead, so the application would not be importable.
    "${COMPOSE[@]}" exec -T -e PYTHONPATH=/ "${SUT}" \
        python /system_test/tools/trigger_overdues.py
}

# The phase sequence. `set -e` stops at the first failing phase and sends us
# into the EXIT trap, which dumps every service's log and tears the stack down,
# so a later phase never runs against a world an earlier one already broke.
run_assertions() {
    local head_before_restart postponed_to

    banner "phase 1: the daemon's first pass"
    wait_for_pass 1
    run_phase test_first_pass.py

    banner "phase 2: restart and idempotency"
    head_before_restart="$(git_head)"
    log "gitserver HEAD before the restart: ${head_before_restart}"
    restart_sut
    wait_for_pass 2
    run_phase test_second_pass.py \
        -e "KSIEMGOWY_PRE_RESTART_HEAD=${head_before_restart}"

    banner "phase 3a: overdue reminder over real SMTP"
    trigger_overdues "running the overdue notifier for the first time"
    run_phase test_overdues.py
    # What phase 3a actually saw in the database, not what phase 3b could
    # work out for itself: a window recomputed from 3b's idea of now would
    # accept a column that had been cleared and postponed again in between,
    # which is exactly the failure the phase exists to catch.
    postponed_to="$(read_observation notify_overdue_no_earlier_than)"
    log "notify_overdue_no_earlier_than as phase 3a observed it:" \
        "${postponed_to}"

    banner "phase 3b: running the overdue notifier again changes nothing"
    trigger_overdues "running the overdue notifier for the second time"
    run_phase test_overdues_second_trigger.py \
        -e "KSIEMGOWY_POSTPONED_TO=${postponed_to}"

    # Last on purpose: the daemon is expected to die here and stay dead, so no
    # later phase could run against a live one anyway.
    banner "phase 4: an outgoing transfer, and the add_expense() defect"
    deliver_fixture "${KSIEMGOWY_FIXTURE_OUT}"
    restart_sut
    wait_for_pass_or_exit 3
    capture_daemon_evidence
    run_phase test_expense.py
}

main() {
    log_timeouts
    ensure_no_stack_is_running
    trap cleanup EXIT
    trap on_interrupt INT TERM
    prepare_env
    load_secrets
    build_images
    start_dependencies
    wait_for_healthy
    start_sut
    run_assertions
    log "PASSED"
}

main "$@"

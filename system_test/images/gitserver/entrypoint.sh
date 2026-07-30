#!/usr/bin/env bash
#
# Entrypoint of the system test's git-over-SSH server.
#
# Installs the mounted public deploy key as the git user's authorized_keys,
# seeds the bare repository ksiemgowy pushes to, then hands the process over
# to sshd in the foreground so its logs end up in `docker logs`.
set -euo pipefail

DEPLOY_KEY_PUB="${DEPLOY_KEY_PUB:-/deploy_key.pub}"
GIT_HOME="/home/git"
REPO_DIR="${REPO_DIR:-/srv/git/homepage.git}"
# Must match DUES_FILE_PATH in the generated config.yaml.
DUES_FILE_PATH="${DUES_FILE_PATH:-_data/dues.yml}"
# Whatever a plain `git clone` checks out, i.e. what the bare repo's HEAD
# points at. ksiemgowy pushes with a bare `git push`, so the cloned branch and
# this one have to be the same.
DEFAULT_BRANCH="${DEFAULT_BRANCH:-master}"

install_authorized_keys() {
    if [ ! -r "${DEPLOY_KEY_PUB}" ]; then
        echo "entrypoint: ${DEPLOY_KEY_PUB} is missing;" \
             "mount the generated deploy_key.pub there" >&2
        exit 1
    fi
    # sshd refuses to read an authorized_keys file that is group- or
    # world-writable, or that lives under a directory that is.
    mkdir -p "${GIT_HOME}/.ssh"
    cat "${DEPLOY_KEY_PUB}" >"${GIT_HOME}/.ssh/authorized_keys"
    chown -R git:git "${GIT_HOME}/.ssh"
    chmod 0700 "${GIT_HOME}/.ssh"
    chmod 0600 "${GIT_HOME}/.ssh/authorized_keys"
    echo "entrypoint: installed $(wc -l <"${GIT_HOME}/.ssh/authorized_keys")" \
         "authorized key(s) for user git"
}

# A deliberately stale report. It has to deserialize through
# ksiemgowy/homepage_updater.py:deserialize, which indexes exactly these seven
# top-level keys, and dues_last_updated has to parse with "%d-%m-%Y" in
# is_local_state_newer(). Dated 2020 so that the daemon's freshly computed
# report always wins and the "local state is newer -> push" branch runs.
write_stale_dues() {
    local path="$1"
    mkdir -p "$(dirname "${path}")"
    cat >"${path}" <<'EOF'
balance_so_far: 0.0
balances_by_account_labels: {}
dues_last_updated: 01-01-2020
dues_num_subscribers: 0
dues_total_lastmonth: 0.0
extra_monthly_reservations: 0
monthly:
  Bilans: {}
  Przychody: {}
  Saldo: {}
  Wydatki: {}
EOF
}

seed_repository() {
    if [ -d "${REPO_DIR}" ]; then
        echo "entrypoint: ${REPO_DIR} already exists, leaving it alone"
        return
    fi

    mkdir -p "$(dirname "${REPO_DIR}")"
    git init --quiet --bare --initial-branch="${DEFAULT_BRANCH}" "${REPO_DIR}"

    local seed
    seed="$(mktemp -d)"
    git init --quiet --initial-branch="${DEFAULT_BRANCH}" "${seed}"
    git -C "${seed}" config user.name "ksiemgowy system test"
    git -C "${seed}" config user.email "systemtest@ksiemgowy.test"
    write_stale_dues "${seed}/${DUES_FILE_PATH}"
    git -C "${seed}" add "${DUES_FILE_PATH}"
    git -C "${seed}" commit --quiet -m "Seed a stale dues report"
    git -C "${seed}" push --quiet "${REPO_DIR}" "${DEFAULT_BRANCH}"
    rm -rf "${seed}"

    # `git init --bare -b` already points HEAD here; say it again so the
    # branch a fresh clone checks out does not depend on git's version.
    git -C "${REPO_DIR}" symbolic-ref HEAD "refs/heads/${DEFAULT_BRANCH}"

    # ksiemgowy pushes as the git user, so the repository must be writable
    # by it - loose objects, packs and refs all get created on push.
    chown -R git:git "$(dirname "${REPO_DIR}")"
    echo "entrypoint: seeded ${REPO_DIR} on branch ${DEFAULT_BRANCH}"
}

main() {
    install_authorized_keys
    seed_repository
    # sshd exits immediately if its privilege separation directory is absent.
    mkdir -p /run/sshd
    echo "entrypoint: starting sshd"
    exec /usr/sbin/sshd -D -e
}

main "$@"

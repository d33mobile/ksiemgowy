#!/usr/bin/env bash
#
# Drops a raw .eml file straight into the test mailbox, bypassing SMTP.
#
# Used to inject extra mBank notifications while the system test is running,
# e.g.:
#
#   docker compose exec mail deliver-fixture.sh /fixtures/mbank-out.eml
#
# The file is written into Maildir/new/ under a unique maildir-style name and
# chowned to the mailbox owner, so dovecot picks it up on the next SELECT.
set -euo pipefail

MAIL_USER="${MAIL_USER:-finanse}"
MAILDIR="${MAILDIR:-/home/${MAIL_USER}/Maildir}"

usage() {
    echo "usage: $(basename "$0") <path-to-.eml> [more.eml ...]" >&2
    exit 2
}

[ "$#" -ge 1 ] || usage

for src in "$@"; do
    if [ ! -r "${src}" ]; then
        echo "deliver-fixture: cannot read ${src}" >&2
        exit 1
    fi

    # Maildir uniqueness: <seconds>.<something unique on this host>.<host>.
    # %N gives nanoseconds and $$ the pid, which is enough to keep several
    # deliveries in the same second apart.
    name="$(date +%s).M$(date +%N)P$$Q${RANDOM}.$(hostname)"
    tmp="${MAILDIR}/tmp/${name}"
    dst="${MAILDIR}/new/${name}"

    # Write into tmp/ first and rename: that is the maildir protocol, and it
    # stops dovecot from ever seeing a half-written message.
    install -o "${MAIL_USER}" -g "${MAIL_USER}" -m 0600 "${src}" "${tmp}"
    mv "${tmp}" "${dst}"
    echo "deliver-fixture: delivered ${src} as new/${name}"
done

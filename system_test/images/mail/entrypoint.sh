#!/usr/bin/env bash
#
# Entrypoint of the system test's mail server: a real postfix (SMTPS/465,
# wrapper mode, SASL via dovecot) and a real dovecot (IMAPS/993) in one
# container.
#
# Responsibilities:
#   1. materialise the mailbox password into dovecot's passwd-file, so that
#      the credential lives only in the environment and never in the image,
#   2. make sure the maildir exists and is owned by the mailbox user,
#   3. seed the maildir with the fixtures we were asked to seed,
#   4. start postfix in the background and exec dovecot in the foreground.
set -euo pipefail

MAIL_USER="${MAIL_USER:-finanse}"
MAIL_DOMAIN="${MAIL_DOMAIN:-ksiemgowy.test}"
# The application logs in with the full address (config.yaml's IMAP_LOGIN),
# so that is the username dovecot must know.
MAIL_LOGIN="${MAIL_LOGIN:-${MAIL_USER}@${MAIL_DOMAIN}}"
MAIL_HOME="/home/${MAIL_USER}"
MAILDIR="${MAILDIR:-${MAIL_HOME}/Maildir}"
FIXTURES_DIR="${FIXTURES_DIR:-/fixtures}"
# Which fixtures to drop into the mailbox at boot, space separated, relative
# to FIXTURES_DIR (absolute paths work too). The outgoing-transfer fixture is
# injected later by the test with deliver-fixture.sh, hence this default.
# Set SEED_FIXTURES= (empty) for an empty mailbox.
SEED_FIXTURES="${SEED_FIXTURES-mbank-in.eml}"
TLS_CERT="${TLS_CERT:-/tls/server.crt}"
TLS_KEY="${TLS_KEY:-/tls/server.key}"
# Must match maillog_file in postfix-main.cf.
MAILLOG="/var/log/maillog"

require_tls_material() {
    local path
    for path in "${TLS_CERT}" "${TLS_KEY}"; do
        if [ ! -r "${path}" ]; then
            echo "entrypoint: ${path} is missing or unreadable; mount the" \
                 "generated system_test/.tmp/tls directory at /tls" >&2
            exit 1
        fi
    done
}

write_passwd_file() {
    if [ -z "${MAIL_PASSWORD:-}" ]; then
        echo "entrypoint: MAIL_PASSWORD is not set; refusing to start with" \
             "an unauthenticated mailbox" >&2
        exit 1
    fi
    case "${MAIL_PASSWORD}" in
        *:*)
            # passwd-file is colon separated and has no escaping.
            echo "entrypoint: MAIL_PASSWORD must not contain a colon" >&2
            exit 1
            ;;
    esac

    local uid gid
    uid="$(id -u "${MAIL_USER}")"
    gid="$(id -g "${MAIL_USER}")"

    # passwd-file format:
    #   user:password:uid:gid:gecos:home:shell:extra_fields
    umask 0077
    printf '%s:{PLAIN}%s:%s:%s::%s::\n' \
        "${MAIL_LOGIN}" "${MAIL_PASSWORD}" "${uid}" "${gid}" "${MAIL_HOME}" \
        >/etc/dovecot/users
    umask 0022
    chown root:dovecot /etc/dovecot/users
    chmod 0640 /etc/dovecot/users
    echo "entrypoint: wrote /etc/dovecot/users for ${MAIL_LOGIN}" \
         "(uid=${uid} gid=${gid} home=${MAIL_HOME})"
}

create_maildir() {
    local sub
    for sub in cur new tmp; do
        mkdir -p "${MAILDIR}/${sub}"
    done
    chown -R "${MAIL_USER}:${MAIL_USER}" "${MAIL_HOME}"
    chmod 0700 "${MAILDIR}"
}

seed_fixtures() {
    local fixture path
    # Seeding happens once per container, not once per start: a
    # `docker restart mail` must not silently duplicate every fixture in the
    # mailbox and turn one observed transfer into two.
    if [ -e "${MAIL_HOME}/.seeded" ]; then
        echo "entrypoint: mailbox already seeded, skipping"
        return
    fi
    for fixture in ${SEED_FIXTURES}; do
        case "${fixture}" in
            /*) path="${fixture}" ;;
            *) path="${FIXTURES_DIR}/${fixture}" ;;
        esac
        if [ ! -r "${path}" ]; then
            echo "entrypoint: fixture ${path} is missing or unreadable" >&2
            exit 1
        fi
        MAIL_USER="${MAIL_USER}" MAILDIR="${MAILDIR}" \
            deliver-fixture.sh "${path}"
    done
    touch "${MAIL_HOME}/.seeded"
    chown "${MAIL_USER}:${MAIL_USER}" "${MAIL_HOME}/.seeded"
    echo "entrypoint: mailbox seeded with $(find "${MAILDIR}/new" -type f \
        | wc -l) message(s)"
}

stream_maillog() {
    # postlogd(8) runs unprivileged, so the file has to exist and be writable
    # by the postfix user before it tries to append to it.
    : >"${MAILLOG}"
    chown postfix:postfix "${MAILLOG}"
    chmod 0644 "${MAILLOG}"
    # Inherits this shell's stdout, which is the container's stdout, and
    # survives the exec below because it is simply reparented to PID 1.
    tail -n +1 -F "${MAILLOG}" &
}

start_postfix() {
    # /etc/mailname feeds myorigin on Debian; keep it consistent with main.cf.
    echo "${MAIL_DOMAIN}" >/etc/mailname
    newaliases
    # Fix up ownership/permissions of the queue directories, which is also
    # what creates /var/spool/postfix/private for dovecot's auth socket.
    postfix set-permissions >/dev/null 2>&1 || true
    postfix check
    postfix start
}

main() {
    require_tls_material
    write_passwd_file
    create_maildir
    seed_fixtures
    stream_maillog
    start_postfix
    echo "entrypoint: starting dovecot in the foreground"
    # dovecot last and in the foreground: it is PID 1's exec target, so the
    # container lives and dies with it, and its logs go straight to stderr.
    exec dovecot -F
}

main "$@"

#!/bin/bash
# Installs or upgrades the mail receiver. Safe to run again: it keeps the
# address, the certificate and the rules.
#
# Usage: sudo ./install.sh --domain=mail.example.com --chasquid-dir=DIR
# where DIR contains a `chasquid` binary built from the version below:
#   git clone --depth=1 --branch=VERSION https://github.com/albertito/chasquid
#   CGO_ENABLED=0 go build -trimpath .
set -euo pipefail

CHASQUID_VERSION=v1.19.0
SPOOL=/var/spool/transfer_pinger

domain=
chasquid_dir=
for arg in "$@"; do
    case "$arg" in
        --domain=*) domain=${arg#*=} ;;
        --chasquid-dir=*) chasquid_dir=${arg#*=} ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done
if [ -z "$domain" ] || [ ! -x "$chasquid_dir/chasquid" ]; then
    echo "--domain and --chasquid-dir are required" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)

for user in chasquid transfer-pinger; do
    id "$user" >/dev/null 2>&1 || useradd --system --user-group \
        --home-dir=/nonexistent --shell=/usr/sbin/nologin "$user"
done

install -m 755 "$chasquid_dir/chasquid" /usr/local/bin/chasquid
echo "$CHASQUID_VERSION" >/usr/local/share/chasquid-version
install -m 755 "$here/../transfer_pinger.py" /usr/local/bin/transfer_pinger
install -m 755 "$here/chasquid-update-check" /usr/local/bin/

# Group-writable, so that chasquid can add e-mails and the pinger can remove
# them; setgid makes the e-mails readable for the pinger.
install -d -o root -g transfer-pinger -m 2770 \
    "$SPOOL" "$SPOOL"/{tmp,new,ignored,failed}

install -d -o root -g chasquid -m 750 /etc/chasquid \
    /etc/chasquid/{domains,certs} \
    "/etc/chasquid/domains/$domain" "/etc/chasquid/certs/$domain"
sed "s/@DOMAIN@/$domain/" "$here/chasquid.conf" >/etc/chasquid/chasquid.conf

# Sending servers encrypt opportunistically and do not verify certificates,
# so a self-signed one is enough and never needs to be renewed.
cert_dir=/etc/chasquid/certs/$domain
if [ ! -e "$cert_dir/fullchain.pem" ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 7300 -subj "/CN=$domain" \
        -addext "subjectAltName=DNS:$domain" -keyout "$cert_dir/privkey.pem" \
        -out "$cert_dir/fullchain.pem" 2>/dev/null
    chgrp chasquid "$cert_dir"/*.pem
    chmod 640 "$cert_dir"/*.pem
fi

# The address is a secret: anyone who knows it can fake a transfer.
aliases=/etc/chasquid/domains/$domain/aliases
if [ ! -e "$aliases" ]; then
    echo "mbank-$(openssl rand -hex 8): | /usr/local/bin/transfer_pinger --spool=$SPOOL receive" >"$aliases"
    chgrp chasquid "$aliases"
    chmod 640 "$aliases"
fi

install -d -m 700 /etc/transfer_pinger
if [ ! -e /etc/transfer_pinger/config.toml ]; then
    echo '# See /usr/local/bin/transfer_pinger for an example.' \
        >/etc/transfer_pinger/config.toml
fi

for unit in chasquid.service transfer-pinger.{service,timer} \
    chasquid-update-check.{service,timer}; do
    install -m 644 "$here/$unit" /etc/systemd/system/
done
systemctl daemon-reload
systemctl enable --quiet chasquid.service transfer-pinger.timer \
    chasquid-update-check.timer
systemctl restart chasquid.service transfer-pinger.timer \
    chasquid-update-check.timer

sleep 2
systemctl is-active --quiet chasquid.service
echo "address: $(cut -d: -f1 "$aliases")@$domain"

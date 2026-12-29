# transfer_pinger

Receives mBank notification e-mails and pings a healthcheck URL whenever a
transfer matches a rule. A payment that stops arriving then raises an alarm in
the healthcheck service.

    mBank -> GMail forwarding -> chasquid -> spool -> transfer_pinger -> ping URL

* `transfer_pinger.py` - the whole program, Python 3.11+, no dependencies. Its
  docstring describes the configuration.
* `deploy/` - systemd units and `install.sh`, which sets up a receive-only
  [chasquid](https://github.com/albertito/chasquid) with one secret address.

## Installing

DNS needs an `A` record and an `MX` record for the domain, and port 25 has to
be open. The header of `deploy/install.sh` explains how to run it; the script
prints the address to forward e-mails to. Rules go to
`/etc/transfer_pinger/config.toml`.

To upgrade chasquid, change `CHASQUID_VERSION` in `install.sh`, build that
version and run the script again. `chasquid-update-check.timer` fails weekly if
there is a newer release. It also pings `PING_URL` from
`/etc/transfer_pinger/update-check.env`, if set, when there is none.

## Operating

* `/var/spool/transfer_pinger/new` - waiting, or being retried for up to a week
* `/var/spool/transfer_pinger/ignored` - no transfers inside, e.g. the GMail
  forwarding confirmation code
* `/var/spool/transfer_pinger/failed` - unknown format, more than one matching
  rule, or a ping that kept failing
* logs: `journalctl -u chasquid -u transfer-pinger`

## Testing

    python -m unittest discover -s transfer_pinger

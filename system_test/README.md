# The ksiemgowy system test

A one-command, end-to-end test of the real `ksiemgowyd` daemon running against
**real** external services: a real IMAP server, a real SMTP server, a real git
remote over SSH, a real PostgreSQL and a real carbon endpoint. No mocks, no
monkeypatching, no `unittest.mock` anywhere. The assertions never import the
application; they look at the running system from the outside, the way a human
with `psql`, an IMAP client and a `git clone` would.

```
make system-test         # run it; exit code is the test result
make system-test-clean   # tear everything down and delete generated state
```

## Why this exists

The repository's own `README.md` says, under *Testing*:

> It would be quite difficult to perform a full end-to-end test for ksiemgowy
> due to the following factors:
> 1. the need to run the IMAP and SMTP server and test their effects
>    side effects,
> 2. that ksiemgowy works in an endless loop, repeating his tasks
>    every (usually long) time.

This is that test. Both difficulties turned out to be tractable:

1. **The servers.** They are real daemons in containers, and the side effects
   really are observed - the confirmation e-mail is read back over IMAP after
   travelling through postfix, the report is read out of a fresh `git clone`,
   the metrics are read out of what the carbon endpoint actually received.
2. **The endless loop.** The daemon does everything once at startup and only
   then schedules itself hourly, so the test drives it by restarting the
   container and waiting - by *polling a condition*, never by sleeping - for
   the log marker that ends a pass. The one routine that is scheduled and never
   run at startup (the overdue notifier, every 77 hours) is invoked directly by
   `tools/trigger_overdues.py` inside the daemon's own container.

The existing "system" test in `test/` is a different thing: it replaces the
mail functionality with mocks. This one replaces nothing.

**The suite adds no modifications to any pre-existing project file.** Every
file it consists of is new: the repository-root `Makefile` and everything under
`system_test/`. `git diff --stat` over the tracked files that existed before is
empty, and stays that way. In particular `ksiemgowy/`, the production
`Dockerfile`, `requirements*.txt`, `docker-compose.yml`, `.gitignore` and
`test/` are untouched - which is also why the two defects the daemon has are
*pinned* here rather than fixed.

## The service map

Six containers, one compose project (`ksiemgowy-systemtest`), one user-defined
network, **no published host ports** - the stack only ever talks to itself.

| Service | What it is | Real, or built for the test? |
|---|---|---|
| `postgres` | `postgres:15-alpine` | **Real**, unmodified upstream image. The database flavour is a choice this suite makes rather than one the application dictates - the one place where the test environment may not match a given deployment. See *Which database* below. |
| `mail` | **Dovecot 2.3.19.1** on IMAPS 993 and **Postfix 3.7.11** on SMTPS 465, stock Debian packages | **Real off-the-shelf daemons.** Only the configuration is ours. Postfix authenticates against dovecot's SASL socket, and delivers to the very maildir dovecot serves, so the whole SMTP → delivery → IMAP round trip is observable. |
| `gitserver` | **OpenSSH `sshd`** + **`git`**, stock Debian packages, one bare repository under `/srv/git` | **Real.** Public-key-only sshd, a real `git-upload-pack`/`git-receive-pack` over a real SSH connection. Nothing is stubbed. |
| `graphite` | ~170 lines of stdlib Python implementing the carbon **plaintext** protocol and appending every line it receives to a log | **Purpose-built stub - be honest about this one.** It is *not* Graphite: no whisper files, no graphite-web, no aggregation, no retention. It is a faithful implementation of the one thing the application uses (`metric value timestamp\n` on a TCP socket, one connection per metric) and a recorder for what arrived. That is the entire protocol under test; a full Graphite would add nothing but minutes of startup. |
| `ksiemgowyd` | The system under test | The image mirrors the production `Dockerfile` line for line and is built with the **repository root** as its context, so it really is built from the repository's own `requirements.txt` and `ksiemgowy/` package. Three deviations, each documented in `images/ksiemgowyd/Dockerfile`: `FROM python:3.8` (see the known bugs below), no `ADD ./config.yaml` (bind-mounted at runtime instead), and `psycopg2-binary` on top of `requirements.txt`. The `ENTRYPOINT ["python", "-m", "ksiemgowy"]` is untouched - the real daemon runs. |
| `tests` | `python:3.11-slim` + pytest, psycopg2, PyYAML, git, openssh-client | The assertions. Not part of the stack: nothing depends on it, it sits in the `tests` compose profile so even a stray `docker compose up` cannot start it, and `run.sh` invokes it once per phase as `docker compose run --rm`. |

`tools/prepare_env.py` runs on the host before anything starts and generates
the whole throwaway environment into `system_test/.tmp/`: an ed25519 deploy
key, a self-signed TLS certificate, the two mBank fixture e-mails (built from
the repository's own `docs/przykladowy_zalacznik_mbanku.html`, re-dated to
today), the daemon's `config.yaml`, `secrets.env`, and `expected.json` - the
single place every assertion draws its expected values from.

### Which database

The application does not have a database flavour. `models.KsiemgowyDB` does
`sqlalchemy.create_engine(database_uri)` on whatever `DATABASE_URI` the config
happens to hold, and that is the whole of it - any SQLAlchemy URL will do, and
which engine is behind it is a deployment decision.

This suite deliberately points it at a real PostgreSQL, because PostgreSQL is
what `ksiemgowy/views_postgres.sql` is written for. But the repository also
ships `ksiemgowy/views.sql`, whose `json_extract()` and `julianday()` are
SQLite, and the production `docker-compose.yml` bind-mounts `db_private/` and
`db_public/` directories, which is what a file-backed database looks like - so
SQLite deployments evidently exist as well. (Neither `.sql` file is applied by
the code; both are hand-maintained sets of reporting views, and the pair of
them is the only evidence in the repository about which engines are in use.)

So this is the one component of the test environment that may differ from the
deployment you care about. Everything else here is exercised the way any
deployment exercises it; the engine is a choice. Note that the choice is not
free-floating either: the assertions talk to the database through `psycopg2`
and `run.sh` brings up a `postgres` service, so pointing the suite at SQLite
would be a change to the suite, not a configuration switch.

### The hardcoded `smtp.gmail.com`

`ksiemgowy.config.MailConfig.smtp_login()` does exactly this:

```python
smtplib.SMTP_SSL("smtp.gmail.com", 465)
```

The host is a literal. The test does not patch it, does not subclass around it
and does not set an environment variable that does not exist. It gives the mail
container a **docker network alias**:

```yaml
networks:
  default:
    aliases: [mail, smtp.gmail.com, mail.ksiemgowy.test]
```

so inside the compose network `smtp.gmail.com` resolves to the test's own
postfix. The certificate is self-signed with `CN=smtp.gmail.com`, which is fine
for the same reason it is fine for the application: both `imaplib.IMAP4_SSL`
and `smtplib.SMTP_SSL` build their context with `ssl._create_stdlib_context()`,
which verifies neither the chain nor the hostname. Zero lines of application
code changed.

## The four phases

`run.sh` sequences them; each is a separate throwaway `tests` container running
one pytest file, so no state leaks between phases. The sync primitive is
`wait_for_pass N`: poll the daemon's log until `maybe_update_dues: done` - the
marker that ends a full cycle - has appeared N times, bailing out early if the
container died. Bounded (180 s by default, see *Timeouts* below); never a blind
`sleep`.

| Phase | File | What it proves |
|---|---|---|
| 1 | `tests/test_first_pass.py` | One full pass really happened, end to end: `bank_actions` holds the booked transfer with every sensitive field **anonymized** (and no plaintext account number anywhere in the row); the confirmation e-mail is fetched back over IMAPS, having been sent over SMTPS with SASL AUTH; a fresh `git clone` over SSH shows exactly one new commit, authored by `ksiemgowy <d33tah+ksiemgowy@gmail.com>`, whose `_data/dues.yml` carries the right totals; and the carbon endpoint received both metrics. |
| 2 | `tests/test_second_pass.py` | Idempotency across a restart. The notification is still sitting in the mailbox - ksiemgowy never deletes mail - so the restarted daemon sees it again. It must not book it twice, must not send a second confirmation, and must not push a second commit. The git server's `HEAD` is captured before the restart and compared byte for byte. |
| 3a / 3b | `tests/test_overdues.py`, `tests/test_overdues_second_trigger.py` | The overdue reminder over real SMTP. `tools/trigger_overdues.py` seeds a member with a 40-day-old payment and calls the real `ksiemgowy.overdues.notify_about_overdues()` inside the daemon's container. 3a asserts the reminder was delivered to the member's own address, with the right account number and a Polish body that survived the UTF-8 round trip, and that `notify_overdue_no_earlier_than` moved into the expected window. 3b runs the trigger a second time and asserts nothing more was sent and that the column still holds, to the microsecond, the timestamp 3a recorded - not merely a plausible one, see below. |
| 4 | `tests/test_expense.py` | What happens when money *leaves* the account - and it is not good. See below. |

### How one phase tells the next one what it saw

Each phase is its own container and remembers nothing, so anything a later
phase has to compare against has to travel through `run.sh` and come back in as
an environment variable. Two assertions depend on that, and both are stronger
for it than a recomputed expectation could be:

* phase 2 gets `KSIEMGOWY_PRE_RESTART_HEAD`, the git server's `HEAD` as `run.sh`
  read it *before* restarting the daemon;
* phase 3b gets `KSIEMGOWY_POSTPONED_TO`, the `notify_overdue_no_earlier_than`
  timestamp *phase 3a itself read out of the database*. Phase 3a writes it into
  `.tmp/observations/` - the only mount the tests container may write to -
  and `run.sh` passes it on. The point is that phase 3b must not recompute the
  expected value from its own idea of "now": such a window accepts anything
  roughly three days and five hours out, and would therefore pass just as
  happily if the column had been cleared and postponed all over again in
  between. Demanding the exact timestamp back leaves the second run nowhere to
  hide.

### Phase 4 is different: it documents a defect

An outgoing transfer is delivered into the mailbox and the daemon is restarted.
ksiemgowy is supposed to book it as an expense. It cannot: it dies with a
`TypeError` (defect #1 below). So phase 4 pins both halves of that:

* the behaviour ksiemgowy *should* have, as `@pytest.mark.xfail(strict=True)` -
  the expense row with a negative `amount_pln` and the right anonymized account
  numbers. `strict=True` means that if somebody fixes `add_expense()` this test
  **fails** with an `XPASS(strict)` whose reason says, in as many words, that
  the defect is fixed and the marker must go. The phase can never quietly stop
  meaning anything;
* the behaviour it *actually* has, as three ordinary passing assertions: the
  container exited non-zero, its last traceback runs from `check_for_updates()`
  through `add_expense()` and ends in the exact SQLAlchemy `TypeError`, and the
  outgoing notification was **never marked as handled** in `observed_email_ids`
  - because `gen_unseen_mbank_emails()` records the message only *after* the
  consumer's loop body returns, and it never returns. That last one is the
  operational sting: the notification stays in the mailbox forever, so every
  restart re-reads it, re-crashes, and no transfer arriving afterwards will
  ever be booked again.

Because the daemon is *expected* to die here, phase 4 runs last and has its own
wait primitive: `wait_for_pass_or_exit`, for which an exited container is a
legitimate outcome to be inspected rather than an infrastructure failure. Only
"neither a completed pass nor an exit within the timeout" is an error. A run
where every phase behaves as expected therefore ends with a dead `ksiemgowyd`
container, exit code **0**, and no log dump - xfail counts as a pass.

The tests container has no docker socket, so it cannot ask docker about a dead
container itself. `run.sh` writes `docker compose ps --format json` and
`docker compose logs` for the daemon into `.tmp/phase4/` and bind-mounts that
directory in read-only.

## Running it

```
make system-test
```

Roughly **1 minute** warm, **2-3 minutes** cold (the first run builds five
images). Prerequisites: Docker with the Compose v2 plugin, `bash`, `python3`
(host-side, stdlib only), `openssl` and `ssh-keygen`. Nothing is installed on
the host and nothing outside `system_test/.tmp/` is written.

The script refuses to start if the compose project already has containers -
another run in progress, or a `KEEP_UP=1` stack still up. It does **not** reuse
them: `prepare_env.py` regenerates every credential, fixture and key, which the
running containers already have bind-mounted, so reuse could only produce a
confusing result. It exits with a message naming the containers and touches
nothing. Tear the old stack down with `make system-test-clean` first.

`Ctrl-C` is handled: the SIGINT trap tears the stack down and exits 130,
without dumping logs (you interrupted it on purpose).

On failure the `EXIT` trap prints `docker compose ps -a` and every service's
timestamped log, then tears the stack down. The teardown is
`docker compose down -v --remove-orphans`, so containers, the named volume and
the network all go; `docker ps -a`, `docker volume ls` and `docker network ls`
have no `ksiemgowy-systemtest` entries afterwards.

## Debugging

Keep the stack alive after the run:

```
KEEP_UP=1 make system-test
# ... poke around ...
make system-test-clean
```

Then, from the repository root (`-f system_test/docker-compose.yml` is what
every command needs; `make system-test-clean` uses the same):

```bash
C="docker compose -f system_test/docker-compose.yml"

$C ps -a                       # what is up, what died, with exit codes
$C logs ksiemgowyd             # the daemon's own log, tracebacks included
$C logs mail                   # postfix + dovecot; every SMTP transaction
$C logs postgres gitserver graphite

# a shell in any container
$C exec ksiemgowyd bash        # the app is installed at /ksiemgowy
$C exec mail bash              # maildir: /home/finanse/Maildir/{new,cur}
$C exec gitserver bash         # bare repo: /srv/git/homepage.git
$C exec postgres psql -U ksiemgowy -d ksiemgowy

# re-run one phase against the stack as it stands
$C run --rm tests pytest -v tests/test_first_pass.py

# what the carbon endpoint received
$C run --rm tests cat /shared/graphite.log

# inject another mBank notification into the running mailbox
$C exec mail deliver-fixture.sh /fixtures/mbank-out.eml
```

Generated state lives in `system_test/.tmp/` (gitignored, recreated from
scratch on every run, deleted by `make system-test-clean`):

| Path | What |
|---|---|
| `config.yaml` | the file bind-mounted into the daemon - the configuration actually under test |
| `expected.json` | every value the assertions compare against |
| `secrets.env` | the credentials, in a form both `run.sh` and compose's `env_file` read |
| `deploy_key`, `deploy_key.pub` | the ed25519 key the daemon pushes with; clone the repo yourself with it |
| `tls/server.{crt,key}` | what dovecot and postfix present |
| `mail-fixtures/*.eml` | the two mBank notifications |
| `phase4/` | the daemon's final state and log, captured for phase 4 |
| `observations/` | what one phase saw and the next one is handed (see above) |

Inside the containers the daemon runs its own `python -m ksiemgowy`; the
`ksiemgowy` package lives at `/ksiemgowy` and the config at
`/etc/ksiemgowy/config.yaml`.

### Timeouts

Every wait in the suite is bounded and every bound can be overridden from the
environment. The defaults are the values below; `run.sh` logs all three at
startup and pytest reports the third one in its header, so a report never
leaves you guessing how patient the run was:

| Variable | Default | What it bounds |
|---|---|---|
| `HEALTH_TIMEOUT` | 180 s | waiting for postgres, mail, gitserver and graphite to report healthy |
| `PASS_TIMEOUT` | 180 s | waiting for a completed pass of the daemon - or, in phase 4, for it to die |
| `KSIEMGOWY_POLL_TIMEOUT_S` | 60 s | `conftest.py`'s `poll_until`: one assertion waiting for mail to be delivered or a metric to arrive |

```bash
HEALTH_TIMEOUT=600 PASS_TIMEOUT=600 KSIEMGOWY_POLL_TIMEOUT_S=180 \
    make system-test     # a slow or heavily loaded machine

PASS_TIMEOUT=10 make system-test   # watching a deliberate breakage fail fast
```

Raise them on a slow machine; lower them when you are breaking something on
purpose and do not want to wait three minutes to be told so. A timeout that
fires prints how long it waited and what it saw in the meantime, so a
too-small override never looks like a broken stack.

## Known bugs this test currently pins

Three real defects turned up while building this. None of them is fixed here -
the suite's constraint is to leave every pre-existing file alone - so each is
either asserted as a known-broken behaviour or worked around in a way that
documents it.

### 1. `add_expense()` cannot insert anything on SQLAlchemy 2.0

*Where:* `ksiemgowy/models.py:197-199` - the offending `**` is on line 198.

```python
def add_expense(self, bank_action: MbankAction) -> None:
    """Adds an expense to the database."""
    bank_action.amount_pln *= -1
    with self.connection.begin():
        self.connection.execute(
            self.bank_actions.insert(), **bank_action.asdict()
        )
```

SQLAlchemy 1.x accepted bound parameters as keyword arguments; 2.0 (which is
what `requirements.txt` resolves to today - 2.0.51) does not, and raises
`TypeError: execute() got an unexpected keyword argument 'sender_acc_no'`.
`add_positive_transfer()`, seven lines above, already passes the same dict
*positionally* and is fine, which is exactly why nothing else notices. The fix
is one pair of asterisks.

The consequence is not a skipped row. `bookkeeping.check_for_updates()` is
called synchronously from `__main__.main()` before anything is scheduled, so
the exception unwinds out of `main()` and the process exits. And because
`gen_unseen_mbank_emails()` marks a message as handled only after the consumer
returns, the offending notification is never recorded - it stays in the mailbox
and kills the daemon again on every subsequent start. One outgoing transfer
takes the service down permanently.

*How this suite reacts:* phase 4, described above. Strict xfail for the
intended behaviour, three passing assertions for the real one. Nothing in the
repository's `test/` ever calls `add_expense()`.

### 2. The production `Dockerfile` cannot run the application

*Where:* `Dockerfile`, line 1 - `FROM python:3.7`.

`ksiemgowy/current_report_builder.py` does `from typing import TypedDict`,
which exists only from Python 3.8 on. A container built from the repository's
own Dockerfile therefore dies with
`ImportError: cannot import name 'TypedDict' from 'typing'` before doing any
work at all. `typing_extensions` does not help; the import names `typing`
explicitly. The project's CI tests on 3.8, so only the Dockerfile is stuck.

*How this suite reacts:* `images/ksiemgowyd/Dockerfile` is the production
Dockerfile with `FROM python:3.8` and a comment explaining why - 3.8 being the
oldest interpreter that can start the daemon at all, and therefore the closest
honest stand-in. Everything else about the image, including the `ENTRYPOINT`,
is verbatim.

### 3. `is_local_state_newer()` compares only the day

*Where:* `ksiemgowy/homepage_updater.py:195-206`, used by `maybe_update_dues()`.

```python
local_modified = datetime.datetime.strptime(
    current_report["dues_last_updated"], "%d-%m-%Y"
)
```

`dues_last_updated` has day granularity, and the push is gated on
`is_local_state_newer(remote_state, current_report)`, i.e. on
`local_modified > remote_modified`. Once the homepage has been updated on a
given day, **no further change can reach it until midnight**, however much the
report changed. A transfer that arrives an hour after the day's first update is
invisible on the website until the next day - which, for a daemon whose entire
job is keeping a public balance current, is a real bug and not a rounding
detail. Note that `do_states_differ()` is *not* what suppresses the second
push; this is.

*How this suite reacts:* it does not assert the bug directly, but phase 2
depends on knowing about it, and says so: the "no second commit" assertion
would pass vacuously if one assumed `do_states_differ()` was doing the work.
When phase 2's non-vacuity was verified by inserting an extra transfer before
the restart, a *same-day* row was not enough to provoke a second push - the
probe had to be dated tomorrow. The phase-2 docstring records both mechanisms
so the next reader does not draw the wrong conclusion from a green run.

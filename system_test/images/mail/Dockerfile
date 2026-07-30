# Mail server for the ksiemgowy system test: a real postfix and a real
# dovecot, both stock Debian packages, in one container.
#
# ksiemgowy talks to it exactly the way it talks to GMail in production:
#   * imaplib.IMAP4_SSL(server)                 -> dovecot, implicit TLS, 993
#   * smtplib.SMTP_SSL("smtp.gmail.com", 465)   -> postfix, wrapper mode, 465
#
# Because postfix considers ksiemgowy.test / smtp.gmail.com local and uses
# home_mailbox = Maildir/, every message the daemon sends is delivered back
# into the very maildir dovecot serves - so the test can observe the whole
# SMTP -> delivery -> IMAP round trip.
#
# Nothing secret is baked in: the mailbox password arrives through the
# MAIL_PASSWORD environment variable and the TLS material is bind-mounted at
# /tls (both produced by tools/prepare_env.py).
FROM debian:bookworm-slim

# postfix's postinst is interactive unless it is preseeded.
RUN echo "postfix postfix/main_mailer_type select Internet Site" \
        | debconf-set-selections \
    && echo "postfix postfix/mailname string mail.ksiemgowy.test" \
        | debconf-set-selections \
    && DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install \
        --no-install-recommends -y \
        dovecot-core \
        dovecot-imapd \
        postfix \
    && rm -rf /var/lib/apt/lists/*

# The mailbox owner has to be a real system user: postfix's local(8) delivers
# to it via local_recipient_maps (unix:passwd.byname), and dovecot's
# passwd-file hands out this uid/gid.
RUN useradd --create-home --shell /usr/sbin/nologin finanse

COPY dovecot.conf /etc/dovecot/dovecot.conf
COPY postfix-main.cf /tmp/postfix-main.cf
COPY postfix-master.cf /tmp/postfix-master.cf

# Appended rather than substituted: postfix honours the last definition of a
# parameter, so the packaged defaults stay in place underneath ours.
#
# `postconf -n` then rewrites main.cf as the resolved set of non-default
# parameters. Without that pass every postfix command would print an
# "overriding earlier entry" warning for each parameter we redefined, which
# would drown out the mail log the test reads.
RUN cat /tmp/postfix-main.cf >>/etc/postfix/main.cf \
    && cat /tmp/postfix-master.cf >>/etc/postfix/master.cf \
    && postconf -n 2>/dev/null >/etc/postfix/main.cf.normalised \
    && mv /etc/postfix/main.cf.normalised /etc/postfix/main.cf \
    && rm -f /tmp/postfix-main.cf /tmp/postfix-master.cf \
    && postconf -n

COPY deliver-fixture.sh /usr/local/bin/deliver-fixture.sh
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/deliver-fixture.sh \
                /usr/local/bin/entrypoint.sh

# 25 is not used by the test; it is exposed only because postfix listens on it
# and hiding that would be misleading.
EXPOSE 25 465 993

# Both daemons have to be up before the compose stack may proceed. bash's
# /dev/tcp avoids pulling in netcat just for this, same as in the gitserver
# image.
HEALTHCHECK --interval=30s --start-period=30s --start-interval=1s \
            --timeout=5s --retries=3 \
    CMD bash -c 'exec 3<>/dev/tcp/127.0.0.1/993 \
                 && exec 4<>/dev/tcp/127.0.0.1/465'

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

# Carbon (Graphite) plaintext endpoint for the ksiemgowy system test.
#
# ksiemgowy's homepage_updater pushes two metrics over a raw TCP socket at the
# end of every pass. It swallows connection errors, so without a real listener
# the graphite assertions would pass vacuously - this image is what makes them
# mean something. It records lines; the test suite does the asserting.
#
# A real graphite-web/whisper stack would add nothing here: the protocol under
# test is a single newline-terminated line per connection.
FROM python:3.11-slim

# Stdlib only - no pip install, nothing to pin.
COPY carbon_sink.py /usr/local/bin/carbon_sink.py
RUN chmod 0755 /usr/local/bin/carbon_sink.py

# Overridable; the defaults are logged on startup.
ENV CARBON_HOST=0.0.0.0 \
    CARBON_PORT=2003 \
    CARBON_LOG_PATH=/shared/graphite.log

# /shared is a volume shared with the tests container, which reads the log to
# assert on the metrics ksiemgowy sent. It is deliberately not declared with
# VOLUME: that would spawn an anonymous volume on every `docker run` that
# forgets the mount, and the system test must leave nothing behind. The sink
# creates the directory itself if it is missing.

# 2003 is carbon's plaintext port.
EXPOSE 2003

# Proves the port accepts a connection, which is exactly what ksiemgowy needs.
# An empty connection records nothing, so the probe cannot pollute the log.
HEALTHCHECK --interval=30s --start-period=30s --start-interval=1s \
            --timeout=5s --retries=3 \
    CMD python -c "import os, socket; \
socket.create_connection(('127.0.0.1', int(os.environ['CARBON_PORT'])), 3).close()"

# -u so that `docker logs` shows every recorded line as it arrives.
ENTRYPOINT ["python", "-u", "/usr/local/bin/carbon_sink.py"]

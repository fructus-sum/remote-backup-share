# The Keeper image. Build it with scripts/build-keeper.sh (it fetches the pinned Backup
# Controller wheel into vendor/ first).
FROM python:3.13.18-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/fructus-sum/remote-backup-share" \
      org.opencontainers.image.licenses="GPL-3.0-or-later" \
      org.opencontainers.image.description="Remote Backup Share Keeper: keeps dated, encrypted backups of a friend's Sender" \
      net.unraid.docker.icon="https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/docs/images/keeper.png"
# The time zone for schedules and the times shown; change it with the TZ setting.
ENV TZ=Europe/London

RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends \
      wireguard-tools wireguard-go cifs-utils openssh-server openssh-client sudo nftables \
      tini iproute2 rsync procps dtach ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# The three accounts Backup Controller needs, plus the one the remote screen signs in as.
RUN groupadd --system backup-readers \
 && useradd --system --no-create-home --shell /usr/sbin/nologin backup-controller \
 && useradd --system --no-create-home --shell /usr/sbin/nologin backup-web \
 && usermod -aG backup-readers backup-controller \
 && usermod -aG backup-readers backup-web \
 && useradd --create-home --shell /bin/bash rbs-remote \
 && usermod -p '*' rbs-remote \
 && mkdir -p /run/sshd

# Backup Controller, from the wheel built by scripts/fetch-bc.sh, with the encryption extra.
COPY vendor/backup_controller-0.7.3-py3-none-any.whl /tmp/bc/
RUN pip install --no-cache-dir /tmp/bc/backup_controller-0.7.3-py3-none-any.whl "cryptography>=42,<52" \
 && rm -rf /tmp/bc

COPY pyproject.toml README.md /src/
COPY LICENSE /usr/share/doc/rbs/LICENSE
COPY src /src/src
# pip is only needed to build the image: remove it and its bundled copy, so their own
# packages (which nothing here uses) are not shipped.
RUN pip install --no-cache-dir /src && rm -rf /src \
 && pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip/_bundled

ENV PYTHONUNBUFFERED=1
VOLUME ["/etc/backup-controller", "/var/lib/backup-controller", "/var/log/backup-controller", \
        "/backups", "/var/lib/rbs"]
# Which release this image is. The build scripts fill these in.
ARG VERSION=unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--", "rbs-keeper"]

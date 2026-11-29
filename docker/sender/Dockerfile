# The Sender image (amd64 only for now). Build it with scripts/build-sender.sh.
# gocryptfs is the upstream static release, pinned by version and SHA-256, never the Debian
# package: version 2.3 serves stale names just after a folder rename, which makes some names
# in the backup impossible to decrypt. The folder-rename test in scripts/integration-sender.sh
# must pass before this pin is ever changed.
FROM python:3.13.9-slim-trixie

ARG GOCRYPTFS_VERSION=2.7.0
ARG GOCRYPTFS_SHA256=3e2e2a5270921e01bfbb46ebc39b614d0146d6961a28de4ba9cc5d43534b8dcf
ADD --checksum=sha256:${GOCRYPTFS_SHA256} \
    https://github.com/rfjakob/gocryptfs/releases/download/v${GOCRYPTFS_VERSION}/gocryptfs_v${GOCRYPTFS_VERSION}_linux-static_amd64.tar.gz \
    /tmp/gocryptfs.tar.gz
RUN tar -xzf /tmp/gocryptfs.tar.gz -C /usr/local/bin gocryptfs gocryptfs-xray \
 && rm /tmp/gocryptfs.tar.gz \
 && gocryptfs -version

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      samba wireguard-tools wireguard-go nftables fuse3 tini iproute2 procps openssh-client \
 && rm -rf /var/lib/apt/lists/*

# The terminal of the remote screen (xterm.js 6.0.0 and its fit add-on, MIT licence). The files
# are checked against SHA256SUMS when the Sender starts.
COPY third_party/xterm /usr/share/rbs/xterm

COPY pyproject.toml README.md /src/
COPY src /src/src
RUN pip install --no-cache-dir /src && rm -rf /src

ENV PYTHONUNBUFFERED=1 \
    SENDER_WG_PORT=51820 \
    SENDER_SUBNET=10.254.0.0/24
# SENDER_ENDPOINT (the public name and port the Keepers dial) has no default: it is needed
# when a Keeper is added. No ports are published here; the user chooses them (the web page is on 8080, home network only).
EXPOSE 8080
VOLUME ["/data", "/appdata"]
HEALTHCHECK --interval=60s --timeout=10s CMD ["rbs-sender", "health"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--", "rbs-sender"]

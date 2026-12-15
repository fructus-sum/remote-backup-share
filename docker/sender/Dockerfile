# The Sender image, for linux/amd64 and linux/arm64. Build it with scripts/build-sender.sh.
# gocryptfs is built from the pinned upstream source release (never the Debian package: version
# 2.3 serves stale names just after a folder rename, which makes some names in the backup
# impossible to decrypt). The folder-rename test in scripts/integration-sender.sh must pass
# before this pin is ever changed. The "src-deps" tarball carries its Go dependencies, so the
# build needs no network after the download. It runs on the build machine and cross-compiles
# (static, no OpenSSL), so both architectures use the same path.
FROM --platform=$BUILDPLATFORM golang:1.26-trixie@sha256:d4ca7b1da911392371dfaa6475e733b7a6426da36ab8d28ccc7b0899c8191cf9 AS gocryptfs
ARG GOCRYPTFS_VERSION=2.7.0
ARG GOCRYPTFS_SHA256=52a271a12bcab3b2e51c0e7baa53a2beeebc9f811d8b28d6b23662a2b70e5680
ARG TARGETARCH
ADD --checksum=sha256:${GOCRYPTFS_SHA256} \
    https://github.com/rfjakob/gocryptfs/releases/download/v${GOCRYPTFS_VERSION}/gocryptfs_v${GOCRYPTFS_VERSION}_src-deps.tar.gz \
    /tmp/gocryptfs-src.tar.gz
RUN mkdir /src && tar -xzf /tmp/gocryptfs-src.tar.gz -C /src --strip-components=1
WORKDIR /src
ENV CGO_ENABLED=0 GOOS=linux GOARCH=${TARGETARCH} GOFLAGS="-trimpath -mod=vendor" GOTOOLCHAIN=local
RUN set -eu; \
    LDF="-X main.GitVersion=v${GOCRYPTFS_VERSION} -X main.GitVersionFuse=[vendored] -X main.BuildDate=$(date -u +%Y-%m-%d)"; \
    mkdir /out; \
    go build -tags without_openssl "-ldflags=$LDF" -o /out/gocryptfs . ; \
    (cd gocryptfs-xray && go build -tags without_openssl "-ldflags=$LDF" -o /out/gocryptfs-xray .)

FROM python:3.13.18-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/fructus-sum/remote-backup-share" \
      org.opencontainers.image.licenses="GPL-3.0-or-later" \
      org.opencontainers.image.description="Remote Backup Share Sender: encrypted, read-only share of your files for friends' Keepers" \
      net.unraid.docker.icon="https://raw.githubusercontent.com/fructus-sum/remote-backup-share/main/docs/images/sender.png"
# The time zone for schedules and the times shown; change it with the TZ setting.
ENV TZ=Europe/London

COPY --from=gocryptfs /out/gocryptfs /out/gocryptfs-xray /usr/local/bin/
RUN gocryptfs -version

RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends \
      samba wireguard-tools wireguard-go nftables fuse3 tini iproute2 procps openssh-client \
 && rm -rf /var/lib/apt/lists/*

# The terminal of the remote screen (xterm.js 6.0.0 and its fit add-on, MIT licence). The files
# are checked against SHA256SUMS when the Sender starts.
COPY third_party/xterm /usr/share/rbs/xterm

COPY pyproject.toml README.md /src/
COPY LICENSE /usr/share/doc/rbs/LICENSE
COPY docs/restore.md /usr/share/rbs/restore.md
COPY src /src/src
# pip is only needed to build the image: remove it and its bundled copy, so their own
# packages (which nothing here uses) are not shipped.
RUN pip install --no-cache-dir /src && rm -rf /src \
 && pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip/_bundled

ENV PYTHONUNBUFFERED=1 \
    SENDER_WG_PORT=51820 \
    SENDER_SUBNET=10.254.0.0/24
# SENDER_ENDPOINT (the public name and port the Keepers dial) has no default: it is needed
# when a Keeper is added. No ports are published here; the user chooses them (the web page is on 8080, home network only).
EXPOSE 8080
VOLUME ["/data", "/appdata"]
HEALTHCHECK --interval=60s --timeout=10s CMD ["rbs-sender", "health"]
# Which release this image is. The build scripts fill these in.
ARG VERSION=unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--", "rbs-sender"]

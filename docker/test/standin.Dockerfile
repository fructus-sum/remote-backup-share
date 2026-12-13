# A stand-in Sender for scripts/integration-keeper.sh. Test use only.
FROM python:3.13.18-slim-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      wireguard-tools samba openssh-client curl iproute2 procps \
 && rm -rf /var/lib/apt/lists/*
COPY ssh_pty.py /opt/ssh_pty.py

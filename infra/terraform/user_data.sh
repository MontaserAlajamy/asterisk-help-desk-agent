#!/bin/bash
# First boot: Docker, AWS CLI v2, the IMDS guard and swap. The stack itself is started by infra/deploy/deploy.sh,
# which reads the keys from SSM Parameter Store through the server's IAM role. Changes here only reach a new server:
# terraform apply -replace=aws_instance.line (deploy.sh applies the same IMDS guard to a running one).
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io docker-compose-v2 iptables unzip curl
systemctl enable --now docker

# Containers on the host network share the host's IMDS access. Only root (dockerd for awslogs, the SSM agent,
# the deploy and timer scripts) may reach 169.254.169.254; the gateway, Asterisk and Postgres run as other users.
cat > /etc/systemd/system/ai-support-line-imds-guard.service <<'UNIT'
[Unit]
Description=Reject instance metadata (IMDS) for non-root users
Before=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -C OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT 2>/dev/null || iptables -I OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT'
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now ai-support-line-imds-guard.service

# AWS CLI v2 (not in Ubuntu 24.04's archive): deploy downloads the code with `aws s3 cp`
curl -fsSL -o /tmp/awscli.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
(cd /tmp && rm -rf aws && unzip -q awscli.zip && ./aws/install --update && rm -rf aws awscli.zip)

if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
mkdir -p /opt/ai-support-line # the code arrives from infra/deploy/remote.sh (the repo is private)

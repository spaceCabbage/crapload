#!/usr/bin/env bash
# Hardened Debian 13 (trixie) / Ubuntu 24.04 VPS provisioning script for Crapload.
# Idempotent and supports --dry-run.
set -euo pipefail

DRY_RUN=false
DEPLOY_USER="${DEPLOY_USER:-deploy}"
SSH_PORT="${SSH_PORT:-22}"
SSH_TAILSCALE_ONLY="${SSH_TAILSCALE_ONLY:-false}"
ALLOW_PUBLIC_HTTP="${ALLOW_PUBLIC_HTTP:-false}"
SWARM_MANAGER="${SWARM_MANAGER:-false}"
SWARM_WORKER="${SWARM_WORKER:-false}"
REGISTRY_ADDR="${REGISTRY_ADDR:-}"
REGISTRY_PORT="${REGISTRY_PORT:-5000}"
DOCKER_USER_ALLOW_PORTS="${DOCKER_USER_ALLOW_PORTS:-}"
SWAP_SIZE_GB="${SWAP_SIZE_GB:-4}"
TAILSCALE_IFACE="${TAILSCALE_IFACE:-tailscale0}"
PUBLIC_IFACE="${PUBLIC_IFACE:-}"

usage() {
  cat <<'EOF'
Usage: ops/provision.sh [OPTIONS]

Provision a hardened Debian 13 / Ubuntu 24.04 VPS for Crapload deployments.

Options:
  --dry-run               Print actions without modifying the system
  --user <name>           Deploy username (default: deploy or $DEPLOY_USER)
  --ssh-port <port>       SSH port (default: 22 or $SSH_PORT)
  --tailscale-ssh         Restrict SSH ingress to Tailscale interface
  --allow-public-http     Allow TCP 80/443 in UFW and DOCKER-USER
  --swarm-manager         Allow Swarm control/overlay + registry over Tailscale only
  --swarm-worker          Allow Swarm gossip/overlay ports over Tailscale only
  --registry <host:port>  Configure Docker insecure-registries for Tailscale registry
  --swap-gb <gb>          Swapfile size in GiB (default: 4, 0 to skip)
  -h, --help              Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      ;;
    --user)
      DEPLOY_USER="${2:?--user requires a value}"
      shift
      ;;
    --ssh-port)
      SSH_PORT="${2:?--ssh-port requires a value}"
      shift
      ;;
    --tailscale-ssh)
      SSH_TAILSCALE_ONLY=true
      ;;
    --allow-public-http)
      ALLOW_PUBLIC_HTTP=true
      ;;
    --swarm-manager)
      SWARM_MANAGER=true
      ;;
    --swarm-worker)
      SWARM_WORKER=true
      ;;
    --registry)
      REGISTRY_ADDR="${2:?--registry requires host:port}"
      shift
      ;;
    --swap-gb)
      SWAP_SIZE_GB="${2:?--swap-gb requires a value}"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

log() {
  printf '[provision] %s\n' "$*"
}

run_cmd() {
  if [ "$DRY_RUN" = true ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

write_managed_file() {
  local dest="$1"
  local mode="$2"
  local content="$3"
  if [ "$DRY_RUN" = true ]; then
    printf '[dry-run] write %s (mode %s)\n' "$dest" "$mode"
    return 0
  fi
  mkdir -p "$(dirname "$dest")"
  printf '%s\n' "$content" > "$dest"
  chmod "$mode" "$dest"
}

if [ "$DRY_RUN" = false ] && [ "${EUID:-$(id -u)}" -ne 0 ]; then
  echo "ERROR: ops/provision.sh must be run as root (or pass --dry-run)." >&2
  exit 1
fi

if [ -z "$PUBLIC_IFACE" ]; then
  PUBLIC_IFACE="$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}' || true)"
  PUBLIC_IFACE="${PUBLIC_IFACE:-eth0}"
fi

if [ "$ALLOW_PUBLIC_HTTP" = true ] && [ -z "$DOCKER_USER_ALLOW_PORTS" ]; then
  DOCKER_USER_ALLOW_PORTS="80,443"
fi

log "Configuring base system (user=$DEPLOY_USER, ssh_port=$SSH_PORT, public_iface=$PUBLIC_IFACE, dry_run=$DRY_RUN)"

# 1. Base packages
run_cmd env DEBIAN_FRONTEND=noninteractive apt-get update -qq
run_cmd env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  ca-certificates \
  curl \
  gnupg \
  lsb-release \
  ufw \
  fail2ban \
  unattended-upgrades \
  apt-listchanges \
  iptables \
  sudo

# 2. Swapfile setup
if [ "${SWAP_SIZE_GB}" -gt 0 ] 2>/dev/null; then
  if [ "$DRY_RUN" = true ] || [ ! -f /swapfile ]; then
    log "Configuring ${SWAP_SIZE_GB}G /swapfile"
    if [ "$DRY_RUN" = true ]; then
      printf '[dry-run] fallocate -l %sG /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile\n' "$SWAP_SIZE_GB"
    else
      if ! fallocate -l "${SWAP_SIZE_GB}G" /swapfile 2>/dev/null; then
        dd if=/dev/zero of=/swapfile bs=1M count="$((SWAP_SIZE_GB * 1024))" status=none
      fi
      chmod 600 /swapfile
      mkswap /swapfile
      swapon /swapfile
    fi
  fi
  if [ "$DRY_RUN" = true ] || ! grep -qE '^/swapfile[[:space:]]' /etc/fstab 2>/dev/null; then
    if [ "$DRY_RUN" = true ]; then
      printf '[dry-run] append /swapfile entry to /etc/fstab\n'
    else
      printf '/swapfile none swap sw 0 0\n' >> /etc/fstab
    fi
  fi
fi

# 3. Kernel sysctl hardening
SYSCTL_CONF="$(cat <<'EOF'
# Managed by Crapload ops/provision.sh
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
net.ipv4.tcp_syncookies = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv6.conf.all.accept_redirects = 0
net.ipv6.conf.default.accept_redirects = 0
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
vm.swappiness = 10
EOF
)"
write_managed_file /etc/sysctl.d/99-crapload.conf 0644 "$SYSCTL_CONF"
run_cmd sysctl --system

# 4. Non-root deploy user + SSH authorized_keys preservation
if [ "$DRY_RUN" = true ]; then
  printf '[dry-run] ensure user %s exists with sudo/docker groups and authorized_keys\n' "$DEPLOY_USER"
else
  if ! id -u "$DEPLOY_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "$DEPLOY_USER"
  fi
  usermod -aG sudo "$DEPLOY_USER"
  if getent group docker >/dev/null 2>&1; then
    usermod -aG docker "$DEPLOY_USER"
  fi
  deploy_home="$(getent passwd "$DEPLOY_USER" | cut -d: -f6)"
  install -d -m 0700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$deploy_home/.ssh"
  source_keys=""
  if [ -n "${SUDO_USER:-}" ] && [ -f "/home/${SUDO_USER}/.ssh/authorized_keys" ]; then
    source_keys="/home/${SUDO_USER}/.ssh/authorized_keys"
  elif [ -f /root/.ssh/authorized_keys ]; then
    source_keys="/root/.ssh/authorized_keys"
  fi
  if [ -n "$source_keys" ] && [ ! -s "$deploy_home/.ssh/authorized_keys" ]; then
    install -m 0600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$source_keys" "$deploy_home/.ssh/authorized_keys"
  fi
fi

if [ "${ALLOW_PASSWORDLESS_SUDO:-true}" = true ]; then
  write_managed_file "/etc/sudoers.d/99-crapload-${DEPLOY_USER}" 0440 \
    "${DEPLOY_USER} ALL=(ALL) NOPASSWD:ALL"
fi

# 5. SSH hardening
SSH_CONF="$(cat <<EOF
# Managed by Crapload ops/provision.sh
Port ${SSH_PORT}
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitEmptyPasswords no
X11Forwarding no
AllowAgentForwarding no
MaxAuthTries 3
ClientAliveInterval 300
ClientAliveCountMax 2
EOF
)"
write_managed_file /etc/ssh/sshd_config.d/99-crapload.conf 0644 "$SSH_CONF"
if [ "$DRY_RUN" = false ]; then
  if sshd -t 2>/dev/null; then
    systemctl reload ssh || systemctl reload sshd || true
  fi
fi

# 6. Docker Engine + hardened daemon.json
if [ "$DRY_RUN" = true ]; then
  printf '[dry-run] install Docker Engine if missing and configure /etc/docker/daemon.json\n'
else
  if ! command -v docker >/dev/null 2>&1; then
    . /etc/os-release
    install -d -m 0755 /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/${ID}/gpg" | gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
    chmod a+r /etc/apt/keyrings/docker.gpg
    printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/%s %s stable\n' \
      "$(dpkg --print-architecture)" "$ID" "${VERSION_CODENAME:-trixie}" > /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
      docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    usermod -aG docker "$DEPLOY_USER" || true
  fi
fi

LIVE_RESTORE_VALUE="true"
if [ "$SWARM_MANAGER" = true ] || [ "$SWARM_WORKER" = true ]; then
  LIVE_RESTORE_VALUE="false"
fi

INSECURE_REG_BLOCK=""
if [ -n "$REGISTRY_ADDR" ]; then
  INSECURE_REG_BLOCK="$(cat <<EOF
,
  "insecure-registries": ["${REGISTRY_ADDR}"]
EOF
)"
fi

DOCKER_DAEMON_JSON="$(cat <<EOF
{
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "5"
  },
  "no-new-privileges": true,
  "live-restore": ${LIVE_RESTORE_VALUE}${INSECURE_REG_BLOCK}
}
EOF
)"
write_managed_file /etc/docker/daemon.json 0644 "$DOCKER_DAEMON_JSON"
if [ "$DRY_RUN" = true ]; then
  printf '[dry-run] daemon.json "live-restore": %s insecure-registries=%s\n' \
    "$LIVE_RESTORE_VALUE" "${REGISTRY_ADDR:-none}"
elif systemctl is-active --quiet docker 2>/dev/null; then
  systemctl reload docker || systemctl restart docker || true
fi

# 7. UFW default-deny incoming + Tailscale-first rules
run_cmd ufw default deny incoming
run_cmd ufw default allow outgoing
run_cmd ufw allow 41641/udp
run_cmd ufw allow in on "$TAILSCALE_IFACE"
if [ "$SSH_TAILSCALE_ONLY" = true ]; then
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port "$SSH_PORT" proto tcp
else
  run_cmd ufw allow "${SSH_PORT}/tcp"
fi
if [ "$SWARM_MANAGER" = true ]; then
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 2377 proto tcp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 7946 proto tcp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 7946 proto udp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 4789 proto udp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port "$REGISTRY_PORT" proto tcp
elif [ "$SWARM_WORKER" = true ]; then
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 7946 proto tcp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 7946 proto udp
  run_cmd ufw allow in on "$TAILSCALE_IFACE" to any port 4789 proto udp
fi
if [ "$ALLOW_PUBLIC_HTTP" = true ]; then
  run_cmd ufw allow 80/tcp
  run_cmd ufw allow 443/tcp
fi
run_cmd ufw --force enable

# 8. Anti-Docker-UFW-bypass DOCKER-USER iptables chain + systemd persistence
DOCKER_USER_SCRIPT="$(cat <<EOF
#!/usr/bin/env bash
set -euo pipefail

TAILSCALE_IFACE="${TAILSCALE_IFACE}"
PUBLIC_IFACE="${PUBLIC_IFACE}"
ALLOW_PORTS="${DOCKER_USER_ALLOW_PORTS}"

ensure_chain() {
  local bin="\$1"
  command -v "\$bin" >/dev/null 2>&1 || return 0
  "\$bin" -N DOCKER-USER 2>/dev/null || true
  "\$bin" -F DOCKER-USER
  "\$bin" -A DOCKER-USER -i lo -j RETURN
  "\$bin" -A DOCKER-USER -i "\$TAILSCALE_IFACE" -j RETURN
  "\$bin" -A DOCKER-USER -i docker0 -o docker0 -j RETURN
  "\$bin" -A DOCKER-USER -i br-+ -o br-+ -j RETURN
  "\$bin" -A DOCKER-USER -i docker_gwbridge -o docker_gwbridge -j RETURN
  "\$bin" -A DOCKER-USER -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
  if [ -n "\$ALLOW_PORTS" ]; then
    IFS=',' read -r -a ports <<< "\$ALLOW_PORTS"
    for port in "\${ports[@]}"; do
      port="\${port// /}"
      [ -z "\$port" ] && continue
      "\$bin" -A DOCKER-USER -i "\$PUBLIC_IFACE" -p tcp --dport "\$port" -j RETURN
    done
  fi
  "\$bin" -A DOCKER-USER -i "\$PUBLIC_IFACE" -j DROP
  "\$bin" -A DOCKER-USER -j RETURN
}

ensure_chain iptables
ensure_chain ip6tables
EOF
)"
write_managed_file /etc/iptables/crapload-docker-user.sh 0755 "$DOCKER_USER_SCRIPT"

DOCKER_USER_UNIT="$(cat <<'EOF'
[Unit]
Description=Crapload DOCKER-USER anti-UFW-bypass firewall chain
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/etc/iptables/crapload-docker-user.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
)"
write_managed_file /etc/systemd/system/crapload-docker-user.service 0644 "$DOCKER_USER_UNIT"
if [ "$DRY_RUN" = false ]; then
  systemctl daemon-reload
  systemctl enable --now crapload-docker-user.service
fi

# 9. Fail2ban SSH jail
FAIL2BAN_JAIL="$(cat <<EOF
[sshd]
enabled = true
port = ${SSH_PORT}
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
EOF
)"
write_managed_file /etc/fail2ban/jail.d/99-crapload.conf 0644 "$FAIL2BAN_JAIL"
if [ "$DRY_RUN" = false ]; then
  systemctl enable --now fail2ban
  systemctl restart fail2ban || true
fi

# 10. Unattended upgrades
AUTO_UPGRADES="$(cat <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
)"
write_managed_file /etc/apt/apt.conf.d/20auto-upgrades 0644 "$AUTO_UPGRADES"
if [ "$DRY_RUN" = false ]; then
  systemctl enable --now unattended-upgrades || true
fi

log "Provisioning complete."

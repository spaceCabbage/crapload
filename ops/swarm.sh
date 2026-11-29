#!/usr/bin/env bash
# Single-node-to-multi-node Docker Swarm lifecycle & scale-out helper for Crapload.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="${APP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"

load_env_file() {
  local file="$1"
  [ -f "$file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [ -z "$line" ] && continue
    case "$line" in
      \#*) continue ;;
      export\ *) line="${line#export }" ;;
    esac
    case "$line" in
      *=*)
        local key="${line%%=*}"
        local val="${line#*=}"
        key="${key//[[:space:]]/}"
        [ -z "$key" ] && continue
        if [[ "$val" =~ ^\"(.*)\"$ ]]; then
          val="${BASH_REMATCH[1]}"
        elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
          val="${BASH_REMATCH[1]}"
        fi
        export "${key}=${val}"
        ;;
    esac
  done < "$file"
}

cd "$APP_ROOT"
load_env_file "$APP_ROOT/.env"
if [ -n "${ENV:-}" ]; then
  load_env_file "$APP_ROOT/.env.${ENV}"
fi

STACK_NAME="${STACK_NAME:-${PROJECT_NAME:-crapload}}"
REGISTRY_HOST="${REGISTRY_HOST:-127.0.0.1}"
REGISTRY_PORT="${REGISTRY_PORT:-5000}"
REGISTRY_USER="${REGISTRY_USER:-crapload}"
REGISTRY_PASSWORD="${REGISTRY_PASSWORD:-}"
DRY_RUN=false

log() {
  printf '[swarm] %s\n' "$*"
}

run_cmd() {
  if [ "$DRY_RUN" = true ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

usage() {
  cat <<'EOF'
Usage: ops/swarm.sh <subcommand> [options]

Subcommands:
  init [--local | --tailscale] [--stack <name>] [--dry-run]
      Initialize single-node Docker Swarm, label data/edge/registry node,
      bootstrap encrypted overlay network, and prepare private registry auth.
  up [--stack <name>] [--dev] [--ts] [--dry-run]
      Init single-node Swarm (if needed), build & push images to the in-Swarm
      private registry, and deploy docker-stack.yml (+ docker-stack.dev.yml).
  down [--stack <name>] [--dry-run]
      Remove the Swarm stack without shutting down other stacks.
  push [--dry-run]
      Build images and push to REGISTRY_HOST:REGISTRY_PORT.
  join-command [--role worker|manager]
      Print copy-paste provisioning, join, and registry login commands for a new node.
  label <node> <key=val> [...]
      Add Swarm node placement labels (e.g. crapload.edge=true crapload.data=true).
  scale <service>=<replicas> [...]
      Scale Swarm stack services (e.g. server=3 worker=2 ssr=2).
  drain <node> | activate <node> | pause <node>
      Update Swarm node scheduling availability.
  status
      Show Swarm nodes, stack services, and running/failed tasks.
  sync-secrets [--env <env>] [--dry-run]
      Sync sensitive .env keys into versioned Docker Swarm Secrets.
EOF
}

detect_tailscale_ipv4() {
  if command -v tailscale >/dev/null 2>&1; then
    tailscale ip -4 2>/dev/null | head -n 1 || true
  fi
}

ensure_env_secret() {
  local key="$1"
  local file="$APP_ROOT/.env"
  [ -f "$file" ] || return 0
  local current="${!key:-}"
  if [ -n "$current" ]; then
    return 0
  fi
  local generated
  generated="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export "${key}=${generated}"
  if grep -qE "^${key}=" "$file"; then
    python3 -c '
import pathlib, re, sys
path, key, val = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text(encoding="utf-8")
text = re.sub(rf"(?m)^{re.escape(key)}=.*$", f"{key}={val}", text)
path.write_text(text, encoding="utf-8")
' "$file" "$key" "$generated"
  else
    printf '\n%s=%s\n' "$key" "$generated" >> "$file"
  fi
}

ensure_registry_htpasswd() {
  local htpasswd_dir="$APP_ROOT/data/registry"
  local htpasswd_file="$htpasswd_dir/htpasswd"
  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] Ensure $htpasswd_file for user=$REGISTRY_USER"
    return 0
  fi
  mkdir -p "$htpasswd_dir"
  if [ -z "$REGISTRY_PASSWORD" ]; then
    ensure_env_secret REGISTRY_PASSWORD
    REGISTRY_PASSWORD="${REGISTRY_PASSWORD:-}"
  fi
  if command -v htpasswd >/dev/null 2>&1; then
    htpasswd -Bbn "$REGISTRY_USER" "$REGISTRY_PASSWORD" > "$htpasswd_file"
  elif command -v docker >/dev/null 2>&1; then
    docker run --rm --entrypoint htpasswd httpd:2-alpine -Bbn "$REGISTRY_USER" "$REGISTRY_PASSWORD" > "$htpasswd_file"
  else
    log "WARNING: Neither htpasswd nor docker found to hash .htpasswd; skipping htpasswd file."
  fi
  chmod 600 "$htpasswd_file" 2>/dev/null || true
}

docker_login_registry() {
  local target="${REGISTRY_HOST}:${REGISTRY_PORT}"
  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] docker login $target as $REGISTRY_USER"
    return 0
  fi
  if [ -n "${REGISTRY_PASSWORD:-}" ]; then
    printf '%s\n' "$REGISTRY_PASSWORD" | docker login "$target" -u "$REGISTRY_USER" --password-stdin >/dev/null 2>&1 || true
  fi
}

cmd_init() {
  local mode="local"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --local) mode="local" ;;
      --tailscale) mode="tailscale" ;;
      --stack)
        STACK_NAME="${2:?--stack requires a value}"
        shift
        ;;
      --dry-run) DRY_RUN=true ;;
      -h|--help)
        usage
        return 0
        ;;
      *)
        echo "ERROR: Unknown option for init: $1" >&2
        return 1
        ;;
    esac
    shift
  done

  local adv_ip="127.0.0.1"
  if [ "$mode" = "tailscale" ]; then
    local ts_ip
    ts_ip="$(detect_tailscale_ipv4)"
    if [ -z "$ts_ip" ]; then
      echo "ERROR: --tailscale requested, but no Tailscale IPv4 address was found." >&2
      return 1
    fi
    adv_ip="$ts_ip"
    export BIND_IP="$ts_ip"
    export REGISTRY_HOST="$ts_ip"
  fi

  ensure_env_secret SWARM_AGENT_TOKEN
  ensure_env_secret REGISTRY_PASSWORD
  ensure_registry_htpasswd

  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] Would check Swarm state, run 'docker swarm init --advertise-addr $adv_ip' if inactive"
    log "[dry-run] Would label manager node with crapload.data=true crapload.edge=true crapload.registry=true"
    log "[dry-run] Would ensure encrypted overlay network '${STACK_NAME}_internal'"
    return 0
  fi

  local state
  state="$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null || echo inactive)"
  if [ "$state" != "active" ]; then
    log "Initializing single-node Docker Swarm (advertise-addr=${adv_ip})..."
    docker swarm init --advertise-addr "$adv_ip" >/dev/null
  else
    log "Docker Swarm already active."
  fi

  local node_id
  node_id="$(docker info --format '{{.Swarm.NodeID}}')"
  docker node update \
    --label-add crapload.data=true \
    --label-add crapload.edge=true \
    --label-add crapload.registry=true \
    "$node_id" >/dev/null
  log "Labeled node ${node_id:0:12} with data=true edge=true registry=true"
}

cmd_push() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dry-run) DRY_RUN=true ;;
      -h|--help) usage; return 0 ;;
      *) echo "ERROR: Unknown option for push: $1" >&2; return 1 ;;
    esac
    shift
  done

  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] Would build compose images and push to ${REGISTRY_HOST}:${REGISTRY_PORT}"
    return 0
  fi

  docker compose build
  ensure_registry_htpasswd

  # Bootstrap stack-owned registry first if not yet running so first push lands in Swarm cleanly
  if ! docker service inspect "${STACK_NAME}_registry" >/dev/null 2>&1; then
    log "Bootstrapping in-Swarm private registry on ${REGISTRY_HOST}:${REGISTRY_PORT}..."
    local tmp_reg
    tmp_reg="$(mktemp "${TMPDIR:-/tmp}/crapload-reg.XXXXXX.yml")"
    cat > "$tmp_reg" <<EOF
services:
  registry:
    image: registry:2
    environment:
      REGISTRY_STORAGE_DELETE_ENABLED: "true"
      REGISTRY_AUTH: htpasswd
      REGISTRY_AUTH_HTPASSWD_REALM: Crapload Swarm Registry
      REGISTRY_AUTH_HTPASSWD_PATH: /auth/htpasswd
    ports:
      - target: 5000
        published: ${REGISTRY_PORT}
        protocol: tcp
        mode: host
    volumes:
      - registry_data:/var/lib/registry
      - ${APP_ROOT}/data/registry:/auth:ro
    networks:
      - internal
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.labels.crapload.registry == true
volumes:
  registry_data:
networks:
  internal:
    driver: overlay
    attachable: true
    driver_opts:
      encrypted: "true"
EOF
    docker stack deploy -c "$tmp_reg" "$STACK_NAME" >/dev/null
    rm -f "$tmp_reg"
  fi

  local ready=false
  local code
  for _ in $(seq 1 25); do
    code="$(curl -sS -o /dev/null -w '%{http_code}' "http://${REGISTRY_HOST}:${REGISTRY_PORT}/v2/" || echo 000)"
    if [ "$code" = "200" ] || [ "$code" = "401" ]; then
      ready=true
      break
    fi
    sleep 1
  done
  if [ "$ready" != true ]; then
    echo "ERROR: Private registry http://${REGISTRY_HOST}:${REGISTRY_PORT}/v2/ did not become ready." >&2
    return 1
  fi

  docker_login_registry
  docker compose push
}

cmd_up() {
  local dev_mode=false
  local ts_mode=false
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dev) dev_mode=true ;;
      --ts) ts_mode=true ;;
      --stack)
        STACK_NAME="${2:?--stack requires a value}"
        shift
        ;;
      --dry-run) DRY_RUN=true ;;
      -h|--help) usage; return 0 ;;
      *) echo "ERROR: Unknown option for up: $1" >&2; return 1 ;;
    esac
    shift
  done

  if [ "$ts_mode" = true ]; then
    cmd_init --tailscale
  else
    cmd_init --local
  fi
  cmd_push

  local stack_args=(-c docker-stack.yml)
  if [ "$dev_mode" = true ] && [ -f docker-stack.dev.yml ]; then
    stack_args+=(-c docker-stack.dev.yml)
  fi

  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] docker stack deploy ${stack_args[*]} --with-registry-auth $STACK_NAME"
    return 0
  fi

  docker stack deploy "${stack_args[@]}" --with-registry-auth --resolve-image always "$STACK_NAME"
  log "Deployed Swarm stack '$STACK_NAME' (dev=$dev_mode)."
}

cmd_down() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --stack)
        STACK_NAME="${2:?--stack requires a value}"
        shift
        ;;
      --dry-run) DRY_RUN=true ;;
      *) echo "ERROR: Unknown option for down: $1" >&2; return 1 ;;
    esac
    shift
  done
  run_cmd docker stack rm "$STACK_NAME"
}

cmd_join_command() {
  local role="worker"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --role)
        role="${2:?--role requires worker|manager}"
        shift
        ;;
      -h|--help) usage; return 0 ;;
      *) echo "ERROR: Unknown option for join-command: $1" >&2; return 1 ;;
    esac
    shift
  done
  if [ "$role" != "worker" ] && [ "$role" != "manager" ]; then
    echo "ERROR: --role must be 'worker' or 'manager'" >&2
    return 1
  fi

  local ts_ip adv_ip token reg_target
  ts_ip="$(detect_tailscale_ipv4)"
  adv_ip="${ts_ip:-${BIND_IP:-127.0.0.1}}"
  reg_target="${REGISTRY_HOST}:${REGISTRY_PORT}"
  if [ -n "$ts_ip" ] && [ "$REGISTRY_HOST" = "127.0.0.1" ]; then
    reg_target="${ts_ip}:${REGISTRY_PORT}"
  fi
  token="$(docker swarm join-token -q "$role")"

  cat <<EOF
# Run these commands on the new ${role} VPS:
# 1. Harden VPS firewall & configure Swarm + Tailscale private registry trust:
sudo bash ops/provision.sh --swarm-${role} --registry ${reg_target}

# 2. Join the Docker Swarm cluster over Tailscale:
docker swarm join --token ${token} ${adv_ip}:2377

# 3. Log in to the in-Swarm private registry:
printf '%s\n' "\${REGISTRY_PASSWORD}" | docker login ${reg_target} -u ${REGISTRY_USER} --password-stdin

# 4. Back on the manager node, scale stateless services across nodes:
crapload swarm scale server=3 worker=2 ssr=2
EOF
}

cmd_label() {
  if [ "$#" -lt 2 ]; then
    echo "Usage: ops/swarm.sh label <node> <key=val> [...]" >&2
    return 1
  fi
  local node="$1"
  shift
  local args=()
  for kv in "$@"; do
    args+=(--label-add "$kv")
  done
  run_cmd docker node update "${args[@]}" "$node"
}

cmd_scale() {
  if [ "$#" -lt 1 ]; then
    echo "Usage: ops/swarm.sh scale <service>=<replicas> [...]" >&2
    return 1
  fi
  local args=()
  for spec in "$@"; do
    case "$spec" in
      *=*)
        local svc="${spec%%=*}"
        local count="${spec#*=}"
        if [[ "$svc" == "${STACK_NAME}_"* ]]; then
          args+=("${svc}=${count}")
        else
          args+=("${STACK_NAME}_${svc}=${count}")
        fi
        ;;
      *)
        echo "ERROR: Invalid scale spec '$spec' (expected service=count)" >&2
        return 1
        ;;
    esac
  done
  run_cmd docker service scale "${args[@]}"
}

cmd_availability() {
  local mode="$1"
  shift
  if [ "$#" -lt 1 ]; then
    echo "Usage: ops/swarm.sh ${mode} <node>" >&2
    return 1
  fi
  run_cmd docker node update --availability "$mode" "$1"
}

cmd_status() {
  log "=== Nodes ==="
  docker node ls
  echo ""
  log "=== Services (${STACK_NAME}) ==="
  docker stack services "$STACK_NAME" || true
  echo ""
  log "=== Tasks (${STACK_NAME}) ==="
  docker stack ps "$STACK_NAME" --no-trunc || true
}

cmd_sync_secrets() {
  local target_env="${ENV:-}"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --env)
        target_env="${2:?--env requires a value}"
        shift
        ;;
      --dry-run) DRY_RUN=true ;;
      -h|--help) usage; return 0 ;;
      *) echo "ERROR: Unknown option for sync-secrets: $1" >&2; return 1 ;;
    esac
    shift
  done

  if [ -n "$target_env" ] && [ -f "$APP_ROOT/.env.${target_env}" ]; then
    load_env_file "$APP_ROOT/.env.${target_env}"
  fi

  local secret_keys=(
    SECRET_KEY
    POSTGRES_PASSWORD
    REDIS_PASSWORD
    STRIPE_API_KEY
    STRIPE_WEBHOOK_SECRET
    BACKUP_ENCRYPTION_KEY
    SWARM_AGENT_TOKEN
    REGISTRY_PASSWORD
  )
  for key in "${secret_keys[@]}"; do
    local val="${!key:-}"
    [ -z "$val" ] && continue
    local digest
    digest="$(printf '%s' "$val" | sha256sum | cut -c1-8)"
    local secret_name="${STACK_NAME}_${key,,}_${digest}"
    if [ "$DRY_RUN" = true ]; then
      log "[dry-run] Would ensure Docker Swarm secret '$secret_name' for ${key}_FILE=/run/secrets/${key,,}"
    else
      if ! docker secret inspect "$secret_name" >/dev/null 2>&1; then
        printf '%s' "$val" | docker secret create "$secret_name" - >/dev/null
        log "Created Swarm secret: $secret_name"
      fi
    fi
  done
}

SUBCMD="${1:-help}"
[ "$#" -gt 0 ] && shift

case "$SUBCMD" in
  init) cmd_init "$@" ;;
  up) cmd_up "$@" ;;
  down) cmd_down "$@" ;;
  push) cmd_push "$@" ;;
  join-command) cmd_join_command "$@" ;;
  label) cmd_label "$@" ;;
  scale) cmd_scale "$@" ;;
  drain) cmd_availability drain "$@" ;;
  activate) cmd_availability active "$@" ;;
  pause) cmd_availability pause "$@" ;;
  status) cmd_status "$@" ;;
  sync-secrets) cmd_sync_secrets "$@" ;;
  -h|--help|help) usage ;;
  *)
    echo "ERROR: Unknown subcommand '$SUBCMD'" >&2
    usage >&2
    exit 1
    ;;
esac

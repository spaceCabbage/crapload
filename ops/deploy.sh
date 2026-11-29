#!/usr/bin/env bash
# Multi-environment, multi-target Crapload deploy runner with health gate & rollback.
set -euo pipefail

ENV="${ENV:-production}"
DEPLOY_TARGET="${DEPLOY_TARGET:-swarm}"
SKIP_PRE_DEPLOY_BACKUP="${SKIP_PRE_DEPLOY_BACKUP:-false}"
HEALTH_RETRIES="${HEALTH_RETRIES:-30}"
HEALTH_SLEEP="${HEALTH_SLEEP:-2}"
DRY_RUN=false

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="${APP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"

usage() {
  cat <<'EOF'
Usage: ops/deploy.sh [OPTIONS]

Deploy a Crapload application to development, staging, or production.

Options:
  --env <env>           Target environment: development|staging|production
  --target <target>     Deploy target: compose|swarm|systemd
  --skip-backup         Skip pre-deploy database snapshot
  --dry-run             Validate config and print deploy steps without mutating
  -h, --help            Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --env)
      ENV="${2:?--env requires a value}"
      shift
      ;;
    --target)
      DEPLOY_TARGET="${2:?--target requires a value}"
      shift
      ;;
    --skip-backup)
      SKIP_PRE_DEPLOY_BACKUP=true
      ;;
    --dry-run)
      DRY_RUN=true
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

case "$ENV" in
  development|staging|production) ;;
  *)
    echo "ERROR: Invalid ENV='$ENV' (expected development|staging|production)" >&2
    exit 1
    ;;
esac

case "$DEPLOY_TARGET" in
  compose|swarm|systemd) ;;
  *)
    echo "ERROR: Invalid DEPLOY_TARGET='$DEPLOY_TARGET' (expected compose|swarm|systemd)" >&2
    exit 1
    ;;
esac

log() {
  printf '[deploy:%s:%s] %s\n' "$ENV" "$DEPLOY_TARGET" "$*"
}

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
        # Strip matching surrounding quotes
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
load_env_file "$APP_ROOT/.env.${ENV}"
export ENVIRONMENT="$ENV"

crapload_bin() {
  if command -v crapload >/dev/null 2>&1; then
    printf 'crapload'
  elif command -v uv >/dev/null 2>&1; then
    printf 'uv run crapload'
  else
    printf 'python3 -m crapload'
  fi
}

CRAPLOAD_CMD="$(crapload_bin)"

# 1. Pre-deploy validation via crapload doctor & secret checks
log "Running configuration & security checks..."
if [ "$ENV" = "staging" ] || [ "$ENV" = "production" ]; then
  secret="${SECRET_KEY:-}"
  if [ -z "$secret" ] || [ "$secret" = "crapload-insecure-dev-key-change-me" ] || [ "${#secret}" -lt 32 ]; then
    echo "ERROR: SECRET_KEY must be set (>= 32 chars, non-default) for $ENV deploy." >&2
    exit 1
  fi
fi

if ! $CRAPLOAD_CMD doctor --json >/dev/null 2>&1; then
  log "crapload doctor reported issues:"
  $CRAPLOAD_CMD doctor --json || true
  if [ "$DRY_RUN" = false ]; then
    exit 1
  fi
fi

# 2. Pre-deploy encrypted DB snapshot
BACKUP_ARTIFACT=""
if [ "$SKIP_PRE_DEPLOY_BACKUP" != true ] && [ -x "$SCRIPT_DIR/backup.sh" ]; then
  if [ "$DRY_RUN" = true ]; then
    log "[dry-run] Would run $SCRIPT_DIR/backup.sh backup"
  else
    log "Creating pre-deploy encrypted database snapshot..."
    BACKUP_ARTIFACT="$("$SCRIPT_DIR/backup.sh" backup | tail -n 1 || true)"
  fi
fi

# 3. Record previous image for rollback
PREVIOUS_IMAGE_ID=""
SERVICE_NAME="${DEPLOY_SERVICE_NAME:-server}"
if [ "$DEPLOY_TARGET" = "compose" ] && command -v docker >/dev/null 2>&1; then
  PREVIOUS_IMAGE_ID="$(docker compose ps -q "$SERVICE_NAME" 2>/dev/null | xargs -r docker inspect --format='{{.Image}}' 2>/dev/null | head -n 1 || true)"
  if [ -n "$PREVIOUS_IMAGE_ID" ]; then
    docker tag "$PREVIOUS_IMAGE_ID" "crapload-rollback:${ENV}" 2>/dev/null || true
  fi
fi

MIGRATED=false
rollback_deploy() {
  log "ERROR: Health check failed; initiating rollback!"
  if [ "$DEPLOY_TARGET" = "compose" ] && [ -n "$PREVIOUS_IMAGE_ID" ]; then
    local target_img
    target_img="$(docker compose config --images 2>/dev/null | grep -E "(^|/)${SERVICE_NAME}(:|$)" | head -n 1 || true)"
    if [ -n "$target_img" ] && docker image inspect "crapload-rollback:${ENV}" >/dev/null 2>&1; then
      docker tag "crapload-rollback:${ENV}" "$target_img" || true
    fi
    docker compose up -d --no-build --remove-orphans || true
  elif [ "$DEPLOY_TARGET" = "swarm" ]; then
    docker service rollback "${STACK_NAME:-crapload}_${SERVICE_NAME}" || true
  elif [ "$DEPLOY_TARGET" = "systemd" ]; then
    sudo systemctl restart "${SYSTEMD_UNIT:-crapload.service}" || true
  fi

  if [ "$MIGRATED" = true ]; then
    log "NOTICE: Migrations ran prior to rollback. Review 'crapload rollback' or restore snapshot: ${BACKUP_ARTIFACT:-see ops/backup.sh}."
  fi
}

# 4. Build / pull, migrate, and switch traffic
if [ "$DRY_RUN" = true ]; then
  log "[dry-run] Would build/pull, run migrations, swap $DEPLOY_TARGET services, and poll health."
  exit 0
fi

case "$DEPLOY_TARGET" in
  compose)
    log "Building and pulling compose images..."
    docker compose pull --ignore-pull-failures || true
    docker compose build
    log "Ensuring database & cache services are up..."
    docker compose up -d postgres redis || docker compose up -d
    log "Running transactional database migrations..."
    if docker compose run --rm --no-deps "$SERVICE_NAME" crapload migrate; then
      MIGRATED=true
    else
      $CRAPLOAD_CMD migrate && MIGRATED=true
    fi
    log "Switching compose services..."
    docker compose up -d --remove-orphans
    ;;
  swarm)
    STACK_NAME="${STACK_NAME:-${PROJECT_NAME:-crapload}}"
    STACK_FILE="${STACK_FILE:-docker-stack.yml}"
    if [ ! -f "$STACK_FILE" ]; then
      STACK_FILE="${COMPOSE_FILE:-docker-compose.yml}"
    fi
    if [ "$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null || echo inactive)" != "active" ]; then
      log "Swarm inactive; initializing single-node Swarm manager..."
      if [ -n "${BIND_IP:-}" ] && [ "${BIND_IP}" != "127.0.0.1" ]; then
        "$SCRIPT_DIR/swarm.sh" init --tailscale --stack "$STACK_NAME"
      else
        "$SCRIPT_DIR/swarm.sh" init --local --stack "$STACK_NAME"
      fi
    fi
    log "Building and pushing images to ${REGISTRY_HOST:-127.0.0.1}:${REGISTRY_PORT:-5000}..."
    "$SCRIPT_DIR/swarm.sh" push
    log "Running transactional database migrations..."
    if docker compose run --rm --no-deps "$SERVICE_NAME" crapload migrate; then
      MIGRATED=true
    else
      $CRAPLOAD_CMD migrate && MIGRATED=true
    fi
    log "Deploying Swarm stack '$STACK_NAME' from $STACK_FILE..."
    docker stack deploy -c "$STACK_FILE" --with-registry-auth --resolve-image always "$STACK_NAME"
    ;;
  systemd)
    SYSTEMD_UNIT="${SYSTEMD_UNIT:-crapload.service}"
    log "Running migrations and restarting systemd unit $SYSTEMD_UNIT..."
    $CRAPLOAD_CMD migrate && MIGRATED=true
    sudo systemctl restart "$SYSTEMD_UNIT"
    ;;
esac

# 5. Health check gate
BIND_HOST="${BIND_IP:-127.0.0.1}"
if [ "$DEPLOY_TARGET" = "swarm" ]; then
  PORT="${CADDY_HTTP_PORT:-80}"
else
  PORT="${SERVER_PORT:-8000}"
fi
DEFAULT_HEALTH_URL="http://${BIND_HOST}:${PORT}/api/health"
HEALTH_URL="${HEALTH_URL:-$DEFAULT_HEALTH_URL}"

log "Polling health gate at $HEALTH_URL (retries=$HEALTH_RETRIES, interval=${HEALTH_SLEEP}s)..."
healthy=false
for attempt in $(seq 1 "$HEALTH_RETRIES"); do
  if curl -fsSk --max-time 5 "$HEALTH_URL" >/dev/null 2>&1; then
    healthy=true
    log "Health check passed on attempt $attempt."
    break
  fi
  sleep "$HEALTH_SLEEP"
done

if [ "$healthy" != true ]; then
  rollback_deploy
  exit 1
fi

log "Deployment succeeded cleanly."

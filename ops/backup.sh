#!/usr/bin/env bash
# Encrypted PostgreSQL + media backup, restore, verify, and systemd timer tool.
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

POSTGRES_HOST="${POSTGRES_HOST:-127.0.0.1}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"
POSTGRES_DB="${POSTGRES_DB:-crapload}"
POSTGRES_USER="${POSTGRES_USER:-crapload}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-crapload}"
MEDIA_ROOT="${MEDIA_ROOT:-$APP_ROOT/data/mediafiles}"
BACKUP_DIR="${BACKUP_DIR:-$APP_ROOT/data/backups}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
BACKUP_ENCRYPTION_KEY="${BACKUP_ENCRYPTION_KEY:-${SECRET_KEY:-}}"
S3_ENDPOINT="${S3_ENDPOINT:-}"
S3_BUCKET="${S3_BUCKET:-}"
S3_ACCESS_KEY="${S3_ACCESS_KEY:-}"
S3_SECRET_KEY="${S3_SECRET_KEY:-}"
S3_REGION="${S3_REGION:-us-east-1}"
S3_PREFIX="${S3_PREFIX:-backups}"

usage() {
  cat <<'EOF'
Usage: ops/backup.sh <subcommand> [args]

Subcommands:
  backup              Create encrypted pg_dump + media archive (+ S3 upload & prune)
  verify <archive>    Decrypt, verify SHA-256 checksums, and validate pg_restore --list
  restore <archive>   Decrypt, verify, and restore database (+ media if present)
  install-timer       Install hardened daily systemd service + 03:15 timer
EOF
}

log() {
  printf '[backup] %s\n' "$*" >&2
}

require_encryption_key() {
  if [ -z "${BACKUP_ENCRYPTION_KEY:-}" ]; then
    echo "ERROR: BACKUP_ENCRYPTION_KEY (or SECRET_KEY) must be set for encrypted backups." >&2
    exit 1
  fi
}

# Pure-stdlib Python helper for authenticated AES-256 envelope & AWS SigV4 S3 ops.
python_s3_helper() {
  python3 - "$@" <<'PYEOF'
import hashlib
import hmac
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode, urlparse


def hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret: str, date_stamp: str, region: str) -> bytes:
    k_date = hmac_sha256(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_reg = hmac_sha256(k_date, region)
    k_svc = hmac_sha256(k_reg, "s3")
    return hmac_sha256(k_svc, "aws4_request")


def sign_request(
    method: str,
    endpoint: str,
    bucket: str,
    access_key: str,
    secret_key: str,
    region: str,
    key: str = "",
    query: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[str, dict[str, str]]:
    parsed = urlparse(endpoint.rstrip("/"))
    base_path = parsed.path.rstrip("/")
    clean_key = key.lstrip("/")
    raw_path = f"{base_path}/{quote(bucket, safe='-_.~')}"
    if clean_key:
        raw_path = f"{raw_path}/{quote(clean_key, safe='-_.~/')}"
    now = datetime.now(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    qs = ""
    if query:
        qs = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query.items()))
    headers = {
        "host": parsed.netloc,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    sorted_h = sorted(headers)
    canon_h = "".join(f"{k}:{headers[k]}\n" for k in sorted_h)
    signed_h = ";".join(sorted_h)
    canon_req = "\n".join([method, raw_path, qs, canon_h, signed_h, payload_hash])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon_req.encode()).hexdigest()])
    sig = hmac.new(signing_key(secret_key, date_stamp, region), sts.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_h}, Signature={sig}"
    )
    url = f"{parsed.scheme}://{parsed.netloc}{raw_path}"
    if qs:
        url = f"{url}?{qs}"
    return url, headers


def s3_configured() -> tuple[str, str, str, str, str]:
    endpoint = os.environ.get("S3_ENDPOINT", "")
    bucket = os.environ.get("S3_BUCKET", "")
    access_key = os.environ.get("S3_ACCESS_KEY", "")
    secret_key = os.environ.get("S3_SECRET_KEY", "")
    region = os.environ.get("S3_REGION", "us-east-1") or "us-east-1"
    return endpoint, bucket, access_key, secret_key, region


cmd = sys.argv[1]
endpoint, bucket, access_key, secret_key, region = s3_configured()

if cmd == "upload":
    local_path, key = sys.argv[2], sys.argv[3]
    with open(local_path, "rb") as f:
        data = f.read()
    url, hdrs = sign_request("PUT", endpoint, bucket, access_key, secret_key, region, key=key, body=data)
    hdrs["Content-Length"] = str(len(data))
    hdrs["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="PUT")
    with urllib.request.urlopen(req, timeout=120) as resp:
        if resp.status not in (200, 201, 204):
            raise SystemExit(f"Upload failed: HTTP {resp.status}")
elif cmd == "download":
    key, local_path = sys.argv[2], sys.argv[3]
    url, hdrs = sign_request("GET", endpoint, bucket, access_key, secret_key, region, key=key)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=120) as resp, open(local_path, "wb") as out:
        out.write(resp.read())
elif cmd == "prune":
    prefix = sys.argv[2].strip("/") + "/"
    retention_days = int(sys.argv[3])
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    url, hdrs = sign_request(
        "GET",
        endpoint,
        bucket,
        access_key,
        secret_key,
        region,
        query={"list-type": "2", "prefix": prefix},
    )
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    for contents in root.findall(".//{*}Contents"):
        key_el = contents.find("{*}Key")
        mod_el = contents.find("{*}LastModified")
        if key_el is None or mod_el is None or not key_el.text or not mod_el.text:
            continue
        mod_dt = datetime.fromisoformat(mod_el.text.replace("Z", "+00:00"))
        if mod_dt < cutoff:
            del_url, del_hdrs = sign_request(
                "DELETE", endpoint, bucket, access_key, secret_key, region, key=key_el.text
            )
            del_req = urllib.request.Request(del_url, headers=del_hdrs, method="DELETE")
            with urllib.request.urlopen(del_req, timeout=30):
                pass
PYEOF
}

encrypt_file() {
  local src="$1"
  local dest="$2"
  require_encryption_key
  local tmp_enc="${dest}.enc.tmp"
  openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 \
    -in "$src" -out "$tmp_enc" -pass env:BACKUP_ENCRYPTION_KEY
  local mac
  mac="$(openssl dgst -sha256 -hmac "$BACKUP_ENCRYPTION_KEY" -r "$tmp_enc" | awk '{print $1}')"
  mv "$tmp_enc" "$dest"
  printf '%s  %s\n' "$mac" "$(basename "$dest")" > "${dest}.hmac"
}

decrypt_file() {
  local src="$1"
  local dest="$2"
  require_encryption_key
  if [ -f "${src}.hmac" ]; then
    local expected actual
    expected="$(awk '{print $1}' "${src}.hmac")"
    actual="$(openssl dgst -sha256 -hmac "$BACKUP_ENCRYPTION_KEY" -r "$src" | awk '{print $1}')"
    if [ "$expected" != "$actual" ]; then
      echo "ERROR: HMAC verification failed for $src" >&2
      exit 1
    fi
  fi
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
    -in "$src" -out "$dest" -pass env:BACKUP_ENCRYPTION_KEY
}

run_pg_dump() {
  local out_file="$1"
  if command -v pg_dump >/dev/null 2>&1; then
    PGPASSWORD="$POSTGRES_PASSWORD" pg_dump \
      --format=custom \
      --host="$POSTGRES_HOST" \
      --port="$POSTGRES_PORT" \
      --username="$POSTGRES_USER" \
      --dbname="$POSTGRES_DB" \
      --file="$out_file"
  elif command -v docker >/dev/null 2>&1 && docker compose ps -q postgres >/dev/null 2>&1; then
    docker compose exec -T -e PGPASSWORD="$POSTGRES_PASSWORD" postgres \
      pg_dump --format=custom --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" > "$out_file"
  else
    echo "ERROR: pg_dump not found on host and no running compose postgres service." >&2
    exit 1
  fi
}

run_pg_restore() {
  local dump_file="$1"
  local mode="${2:-restore}"
  if command -v pg_restore >/dev/null 2>&1; then
    if [ "$mode" = "list" ]; then
      pg_restore --list "$dump_file" >/dev/null
    else
      PGPASSWORD="$POSTGRES_PASSWORD" pg_restore \
        --clean --if-exists --no-owner --no-privileges \
        --host="$POSTGRES_HOST" \
        --port="$POSTGRES_PORT" \
        --username="$POSTGRES_USER" \
        --dbname="$POSTGRES_DB" \
        "$dump_file"
    fi
  elif command -v docker >/dev/null 2>&1 && docker compose ps -q postgres >/dev/null 2>&1; then
    if [ "$mode" = "list" ]; then
      docker compose exec -T postgres pg_restore --list < "$dump_file" >/dev/null
    else
      docker compose exec -T -e PGPASSWORD="$POSTGRES_PASSWORD" postgres \
        pg_restore --clean --if-exists --no-owner --no-privileges \
        --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" < "$dump_file"
    fi
  else
    echo "ERROR: pg_restore not found on host and no running compose postgres service." >&2
    exit 1
  fi
}

fetch_archive_if_remote() {
  local ref="$1"
  local workdir="$2"
  if [[ "$ref" == s3://* ]]; then
    local key="${ref#s3://*/}"
    local target="$workdir/$(basename "$key")"
    python_s3_helper download "$key" "$target"
    python_s3_helper download "${key}.hmac" "${target}.hmac" 2>/dev/null || true
    printf '%s' "$target"
  elif [ -f "$ref" ]; then
    printf '%s' "$ref"
  elif [ -n "$S3_ENDPOINT" ] && [ -n "$S3_BUCKET" ]; then
    local target="$workdir/$(basename "$ref")"
    python_s3_helper download "${S3_PREFIX}/${ref}" "$target"
    python_s3_helper download "${S3_PREFIX}/${ref}.hmac" "${target}.hmac" 2>/dev/null || true
    printf '%s' "$target"
  else
    echo "ERROR: Archive not found: $ref" >&2
    exit 1
  fi
}

cmd_backup() {
  mkdir -p "$BACKUP_DIR"
  local ts stamp archive_name tmpdir
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  archive_name="crapload-${POSTGRES_DB}-${stamp}.tar.gz.enc"
  local dest="$BACKUP_DIR/$archive_name"

  tmpdir="$(mktemp -d)"
  trap 'rm -rf "$tmpdir"' EXIT

  log "Dumping PostgreSQL database '$POSTGRES_DB'..."
  run_pg_dump "$tmpdir/db.dump"

  if [ -d "$MEDIA_ROOT" ] && [ -n "$(ls -A "$MEDIA_ROOT" 2>/dev/null || true)" ]; then
    log "Archiving media from $MEDIA_ROOT..."
    tar -czf "$tmpdir/media.tar.gz" -C "$MEDIA_ROOT" .
  fi

  (
    cd "$tmpdir"
    sha256sum db.dump $([ -f media.tar.gz ] && echo media.tar.gz) > SHA256SUMS
    tar -czf "$tmpdir/bundle.tar.gz" SHA256SUMS db.dump $([ -f media.tar.gz ] && echo media.tar.gz)
  )

  log "Encrypting backup archive..."
  encrypt_file "$tmpdir/bundle.tar.gz" "$dest"

  if [ -n "$S3_ENDPOINT" ] && [ -n "$S3_BUCKET" ] && [ -n "$S3_ACCESS_KEY" ] && [ -n "$S3_SECRET_KEY" ]; then
    local remote_key="${S3_PREFIX}/${archive_name}"
    log "Uploading to S3 bucket '$S3_BUCKET' ($remote_key)..."
    python_s3_helper upload "$dest" "$remote_key"
    python_s3_helper upload "${dest}.hmac" "${remote_key}.hmac"
    log "Pruning remote backups older than ${BACKUP_RETENTION_DAYS} days..."
    python_s3_helper prune "$S3_PREFIX" "$BACKUP_RETENTION_DAYS"
  fi

  log "Pruning local backups older than ${BACKUP_RETENTION_DAYS} days..."
  find "$BACKUP_DIR" -maxdepth 1 -type f \( -name '*.enc' -o -name '*.hmac' \) -mtime +"$BACKUP_RETENTION_DAYS" -delete

  log "Backup written: $dest"
  printf '%s\n' "$dest"
}

cmd_verify() {
  local ref="${1:-}"
  if [ -z "$ref" ]; then
    ref="$(ls -1t "$BACKUP_DIR"/*.enc 2>/dev/null | head -n 1 || true)"
  fi
  if [ -z "$ref" ]; then
    echo "ERROR: verify requires an archive path, s3:// URI, or at least one *.enc file in $BACKUP_DIR." >&2
    exit 1
  fi
  local tmpdir
  tmpdir="$(mktemp -d)"
  trap 'rm -rf "$tmpdir"' EXIT

  local archive_path
  archive_path="$(fetch_archive_if_remote "$ref" "$tmpdir")"
  decrypt_file "$archive_path" "$tmpdir/bundle.tar.gz"
  tar -xzf "$tmpdir/bundle.tar.gz" -C "$tmpdir"
  (
    cd "$tmpdir"
    sha256sum -c SHA256SUMS >/dev/null
  )
  run_pg_restore "$tmpdir/db.dump" list
  log "Verified archive integrity (HMAC + SHA-256 + pg_restore --list): $ref"
}

cmd_restore() {
  local ref="${1:?restore requires an archive path or s3:// URI}"
  local tmpdir
  tmpdir="$(mktemp -d)"
  trap 'rm -rf "$tmpdir"' EXIT

  local archive_path
  archive_path="$(fetch_archive_if_remote "$ref" "$tmpdir")"
  decrypt_file "$archive_path" "$tmpdir/bundle.tar.gz"
  tar -xzf "$tmpdir/bundle.tar.gz" -C "$tmpdir"
  (
    cd "$tmpdir"
    sha256sum -c SHA256SUMS >/dev/null
  )
  log "Restoring PostgreSQL database '$POSTGRES_DB'..."
  run_pg_restore "$tmpdir/db.dump" restore

  if [ -f "$tmpdir/media.tar.gz" ]; then
    log "Restoring media to $MEDIA_ROOT..."
    mkdir -p "$MEDIA_ROOT"
    tar -xzf "$tmpdir/media.tar.gz" -C "$MEDIA_ROOT"
  fi
  log "Restore complete from: $ref"
}

cmd_install_timer() {
  local service_file="/etc/systemd/system/crapload-backup.service"
  local timer_file="/etc/systemd/system/crapload-backup.timer"
  local backup_script="$APP_ROOT/ops/backup.sh"

  cat > "$service_file" <<EOF
[Unit]
Description=Crapload encrypted database and media backup
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=${APP_ROOT}
ExecStart=${backup_script} backup
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=${BACKUP_DIR}
EOF

  cat > "$timer_file" <<'EOF'
[Unit]
Description=Daily Crapload backup timer (03:15 UTC)

[Timer]
OnCalendar=*-*-* 03:15:00
RandomizedDelaySec=5m
Persistent=true

[Install]
WantedBy=timers.target
EOF

  systemctl daemon-reload
  systemctl enable --now crapload-backup.timer
  log "Installed and enabled crapload-backup.timer (daily 03:15:00)."
}

SUBCMD="${1:-}"
[ -z "$SUBCMD" ] && { usage; exit 1; }
shift

case "$SUBCMD" in
  backup) cmd_backup ;;
  verify) cmd_verify "${1:-}" ;;
  restore) cmd_restore "${1:-}" ;;
  install-timer) cmd_install_timer ;;
  -h|--help) usage ;;
  *)
    echo "ERROR: Unknown subcommand: $SUBCMD" >&2
    usage >&2
    exit 1
    ;;
esac

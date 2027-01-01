#!/usr/bin/env bash
# try-on-my-repo.sh. Zero-to-running for the ask-the-codebase webapp.
#
# Does the whole chain: pre-flight checks, bring up ApertureDB, install
# the webapp Python deps, ingest your repo's files and git history, start
# the webapp. Prints the URL when it's ready.
#
# Usage:
#   demo/webapp/try-on-my-repo.sh [REPO_PATH]  # defaults to aperture-nexus itself
#   demo/webapp/try-on-my-repo.sh --down       # stop webapp and compose stack
#   demo/webapp/try-on-my-repo.sh --help
#
# Prerequisites:
#   docker + docker compose 2.39.4+   https://docs.docker.com/get-docker/
#   oras 1.3                          https://oras.land/docs/installation
#   python3 (3.10+)                   https://www.python.org/downloads/
#   git                               https://git-scm.com/downloads
#
# Optional (unlocks the LLM-synthesised answer panel):
#   export ANTHROPIC_API_KEY=sk-ant-... or export OPENAI_API_KEY=sk-...
#
# Idempotent: safe to run multiple times. Re-runs skip services already
# up and ingests that have already happened.

set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
ok()   { echo -e "${GREEN}✓${NC} $*"; }
warn() { echo -e "${YELLOW}!${NC} $*"; }
fail() { echo -e "${RED}✗${NC} $*"; exit 1; }
step() { echo; echo -e "${BLUE}──${NC} $*"; }

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
WEBAPP_PID_FILE="/tmp/nexus-webapp.pid"
WEBAPP_LOG_FILE="/tmp/nexus-webapp.log"

# The compose stack publishes the ADB proxy on this host port. Match the
# aperturedb.env default; callers can override with APERTUREDB_PORT.
APERTUREDB_PORT="${APERTUREDB_PORT:-55556}"
export APERTUREDB_PORT
export APERTUREDB_JSON="${APERTUREDB_JSON:-{\"host\":\"localhost\",\"port\":${APERTUREDB_PORT},\"username\":\"admin\",\"password\":\"admin\",\"use_ssl\":false}}"

TEARDOWN=false
REPO_PATH=""
case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  --down)    TEARDOWN=true ;;
  --*)       fail "unknown flag: $1 (try --help)" ;;
  "")        ;;
  *)         REPO_PATH="$1" ;;
esac

# ---------------------------------------------------------------------------
# Teardown
# ---------------------------------------------------------------------------
if $TEARDOWN; then
  step "stopping the webapp"
  if [[ -f "$WEBAPP_PID_FILE" ]] && kill "$(cat "$WEBAPP_PID_FILE")" 2>/dev/null; then
    ok "webapp stopped (pid $(cat "$WEBAPP_PID_FILE"))"
  else
    warn "no running webapp found (pid file $WEBAPP_PID_FILE missing or stale)"
  fi
  rm -f "$WEBAPP_PID_FILE"

  step "stopping the ApertureDB stack"
  (cd "$REPO_ROOT" && docker compose down)
  ok "stack stopped. Data preserved. Use 'docker compose down -v' to wipe."
  exit 0
fi

# ---------------------------------------------------------------------------
# Pre-flight checks
# ---------------------------------------------------------------------------
step "checking prerequisites"
check_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    fail "$1 not found. Install: $2"
  fi
  ok "$1: $(command -v "$1")"
}
check_cmd docker  "https://docs.docker.com/get-docker/"
check_cmd oras    "https://oras.land/docs/installation"
check_cmd python3 "https://www.python.org/downloads/"
check_cmd git     "https://git-scm.com/downloads"
docker compose version >/dev/null 2>&1 || fail "docker compose plugin missing. Install Docker Desktop or 'docker-compose-plugin'."

# Verify Compose 2.39.4+ (needed for OCI-sourced compose configs).
COMPOSE_VER="$(docker compose version --short 2>/dev/null || echo unknown)"
ok "docker compose: $COMPOSE_VER"
if [[ "$COMPOSE_VER" != "unknown" ]]; then
  awk -v v="$COMPOSE_VER" 'BEGIN{
    split(v, a, "."); maj=a[1]+0; min=a[2]+0; pat=a[3]+0;
    if (maj<2 || (maj==2 && (min<39 || (min==39 && pat<4)))) exit 1
  }' || fail "docker compose 2.39.4+ required (found $COMPOSE_VER). Upgrade Docker Desktop or the compose plugin."
fi

PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
if python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
  ok "python $PY_VER"
else
  fail "python 3.10+ required (found $PY_VER)"
fi

# ---------------------------------------------------------------------------
# Resolve target repo
# ---------------------------------------------------------------------------
if [[ -z "$REPO_PATH" ]]; then
  TARGET="$REPO_ROOT"
  ok "target: $TARGET (aperture-nexus itself; pass a path to run on your own repo)"
else
  TARGET="$(cd "$REPO_PATH" 2>/dev/null && pwd)" || fail "$REPO_PATH does not exist"
  ok "target: $TARGET"
fi
git -C "$TARGET" rev-parse --git-dir >/dev/null 2>&1 || fail "$TARGET is not a git repo"

# ---------------------------------------------------------------------------
# 1. Bring up compose stack (idempotent. docker compose up is a no-op
#    when the services are already running).
# ---------------------------------------------------------------------------
step "starting ApertureDB stack"
(cd "$REPO_ROOT" && docker compose up -d) 2>&1 | tail -5

# Wait for the ApertureDB engine (`occipital` service) to report healthy.
# The compose overlay at aperturedb.compose.yml ships a TCP healthcheck
# on port 55555 inside the container.
step "waiting for ApertureDB to accept connections"
for _ in $(seq 1 60); do
  if docker compose -f "$REPO_ROOT/docker-compose.yml" ps occipital --format json 2>/dev/null \
      | grep -q '"Health":"healthy"'; then
    ok "ApertureDB healthy"
    break
  fi
  sleep 2
done
docker compose -f "$REPO_ROOT/docker-compose.yml" ps occipital --format json 2>/dev/null \
    | grep -q '"Health":"healthy"' \
  || fail "ApertureDB didn't become healthy in 2 minutes. Try: cd $REPO_ROOT && docker compose logs occipital"

# ---------------------------------------------------------------------------
# 2. Install webapp Python deps if needed
# ---------------------------------------------------------------------------
step "installing webapp Python deps (first run only)"
if ! python3 -c "import aperture_nexus, fastapi, sentence_transformers" >/dev/null 2>&1; then
  (cd "$REPO_ROOT" && python3 -m pip install --quiet -e ".[sentence-transformers,ui]") || fail "pip install failed"
  ok "core deps installed"
else
  ok "core deps already present"
fi
python3 -m pip install --quiet anthropic openai 2>/dev/null \
  || warn "anthropic/openai install failed. Webapp will run without LLM synthesis."

# ---------------------------------------------------------------------------
# 3. Ingest
# ---------------------------------------------------------------------------
step "ingesting files from $TARGET"
(cd "$REPO_ROOT" && python3 demo/webapp/ingest.py --repo "$TARGET")
step "ingesting git history from $TARGET"
(cd "$REPO_ROOT" && python3 demo/webapp/ingest_git.py --repo "$TARGET")

# ---------------------------------------------------------------------------
# 4. LLM key check (optional. Webapp runs fine without one.)
# ---------------------------------------------------------------------------
if [[ -z "${ANTHROPIC_API_KEY:-}" && -z "${OPENAI_API_KEY:-}" ]]; then
  warn "no ANTHROPIC_API_KEY or OPENAI_API_KEY set. The webapp will show"
  warn "retrieved chunks and the graph, but no synthesised answer. Export"
  warn "one and re-run to enable LLM synthesis."
fi

# ---------------------------------------------------------------------------
# 5. Start the webapp
# ---------------------------------------------------------------------------
step "starting webapp"
[[ -f "$WEBAPP_PID_FILE" ]] && kill "$(cat "$WEBAPP_PID_FILE")" 2>/dev/null || true
(cd "$REPO_ROOT" && nohup python3 -m uvicorn demo.webapp.app:app --host 127.0.0.1 --port 9001 \
  > "$WEBAPP_LOG_FILE" 2>&1 & echo $! > "$WEBAPP_PID_FILE")

for _ in $(seq 1 30); do
  if curl -s --max-time 1 http://localhost:9001/ >/dev/null 2>&1; then
    echo
    ok "webapp ready: http://localhost:9001"
    ok "ApertureDB Web UI: https://localhost:8443 (http://localhost:8087 redirects there)"
    echo
    echo "   logs:  $WEBAPP_LOG_FILE"
    echo "   stop:  $0 --down"
    exit 0
  fi
  sleep 1
done
fail "webapp didn't come up in 30s. Check $WEBAPP_LOG_FILE"

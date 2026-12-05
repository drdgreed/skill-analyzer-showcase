#!/usr/bin/env bash
# Run a skill-analyzer command inside the boundary.
#   docker/run-isolated.sh canary                      # prove the boundary first (needs the proxy up)
#   docker/run-isolated.sh doctor --live
#   docker/run-isolated.sh analyze /skills/<skill> --root /work/root ...
# Needs: SKILLS_DIR (read-only), WORK_ROOT (run data stays here, on this machine), ANTHROPIC_API_KEY in the environment.
set -euo pipefail
cd "$(dirname "$0")"
: "${SKILLS_DIR:?set SKILLS_DIR}"; : "${WORK_ROOT:?set WORK_ROOT}"
docker compose -f docker-compose.yml up -d egress-proxy
if [ "${1:-}" = "canary" ]; then
  exec docker compose -f docker-compose.yml run --rm --entrypoint canary.sh analyzer --strict
fi
docker compose -f docker-compose.yml run --rm --entrypoint canary.sh analyzer --strict   # refuse to run if the boundary leaks
exec docker compose -f docker-compose.yml run --rm analyzer "$@"

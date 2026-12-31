#!/usr/bin/env bash
# Holds the engine's deploy while a restart would break something: a wave, a release, a run
# or a freeze's Job, as the engine's own GET /busy says (src/convergence/busy.py).
#
#   scripts/wait-until-quiet.sh https://convergence.sustenaut.eu
#
# deploy.yml runs it just before the manifests go to the server. It asks once a minute and
# ends 0 once nothing is open. After WAIT minutes (45) with something still open it ends 1,
# and nothing is deployed. An engine that gives no answer three times in a row is down, or
# older than /busy: a deploy may be what mends it, so it ends 0. DEPLOY_ANYWAY=true asks
# nothing and ends 0. At each look it first asks HELD, k8s-deploy.yml's program, whether the
# engine went back to an earlier version meanwhile: then this deploy won't happen, and the
# rollback waits behind it, so it ends 0 at once and k8s-deploy.yml stops there. INTERVAL and RETRY are the seconds between two looks, and between two
# tries after no answer.
set -euo pipefail

site=${1:?no engine address}
interval=${INTERVAL:-60} retry=${RETRY:-10}
deadline=$((SECONDS + ${WAIT:-45} * 60))

if [[ "${DEPLOY_ANYWAY:-}" == true ]]; then
  echo "::warning::Deployed without asking whether anything is open: started by hand with \"anyway\", or to go back with \"commit\"."
  exit 0
fi

silent=0
while :; do
  if [[ -n "${HELD:-}" ]] && "$HELD" stops; then
    echo "The engine went back to an earlier version meanwhile: not waiting any longer."
    exit 0
  fi
  # Only /busy's own answer counts: not a sign-in page, a proxy's error or half a body.
  if answer=$(curl -fsS --max-time 20 "$site/busy") &&
    open=$(jq -er 'select(.format == "busy/1") | [.open[] | "\(.kind) \(.id) (\(.state) since \(.since))"]
      | "open: " + join(", ")' <<<"$answer"); then
    silent=0
    if [[ "$open" == "open: " ]]; then
      echo "Nothing is open: deploying."
      exit 0
    fi
    if ((SECONDS >= deadline)); then
      echo "::error::Not deployed: after ${WAIT:-45} minutes the engine still has $open. Run this workflow by hand once it ends, or with \"anyway\" to deploy over it."
      exit 1
    fi
    echo "$(date -u +%H:%M:%SZ) Held, $open"
    sleep "$interval"
  else
    silent=$((silent + 1))
    if ((silent == 3)); then
      echo "::warning::The engine did not say whether anything is open, three times in a row: deploying."
      exit 0
    fi
    sleep "$retry"
  fi
done

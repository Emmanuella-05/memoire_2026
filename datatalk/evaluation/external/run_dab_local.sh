#!/usr/bin/env bash
# DAB (DataAgentBench) sur les modèles Ollama locaux, l'un après l'autre, avec points de reprise.
#
#   bash evaluation/external/run_dab_local.sh      # lance ou REPREND là où ça s'est arrêté
#
# - chaque réponse est écrite dans evaluation/results/external/dab-<label>.jsonl dès qu'elle arrive ;
# - à la relance, les réponses déjà obtenues sont gardées (sauf pannes du LLM, refaites) ;
# - à la fin (ou en cas d'arrêt du script), l'état sauvegardé avant DAB est remis À L'IDENTIQUE
#   (sources dont Maison Nova et zahan, correspondances, règles métier, réglages du modèle).
set -u
cd "$(dirname "$0")/../.."

OLLAMA=/opt/homebrew/bin/ollama
LOG=evaluation/results/external/run_dab_local.log
BACKUP="$(ls -d ../sauvegardes/avant_DAB_* | sort | head -1)/data"   # la PREMIÈRE sauvegarde : l'état d'origine
MAX_TRIES=4
MODELS=(
  "qwen2.5-7b:qwen2.5:7b"
  "qwen2.5-14b:qwen2.5:14b"
  "ministral-3-8b:ministral-3:8b"
)

mkdir -p evaluation/results/external
log() { echo "[$(date '+%H:%M:%S')] $*" | tee -a "$LOG"; }
[ -f "$BACKUP/sources.json" ] || { echo "Sauvegarde introuvable : $BACKUP"; exit 1; }

restore() {
  log "Remise en place de l'état d'origine ($BACKUP)"
  python3 evaluation/external/run_external.py restore --from "$BACKUP" 2>&1 | tee -a "$LOG"
}
trap restore EXIT

ensure_services() {
  curl -sf http://localhost:11434/api/version >/dev/null || { log "Ollama arrêté : redémarrage"; nohup "$OLLAMA" serve >/dev/null 2>&1 & sleep 5; }
  if ! curl -sf http://localhost:8000/sources >/dev/null; then
    log "Backend arrêté : docker compose up -d"
    docker compose up -d >/dev/null 2>&1
    for _ in $(seq 1 60); do curl -sf http://localhost:8000/sources >/dev/null && break; sleep 3; done
  fi
}
unload_all() { for m in $("$OLLAMA" ps 2>/dev/null | awk 'NR>1 {print $1}'); do "$OLLAMA" stop "$m" >/dev/null 2>&1; done; }

TOTAL=$(python3 -c "
from pathlib import Path
D=Path('../datasets_recherche/DataAgentBench')
print(2*sum(len(list((D/f'query_{d}').glob('query*/query.json'))) for d in ['bookreview','googlelocal','agnews','civic_unstructured','krama']))")
count_done() {
  python3 - "$1" <<'EOF'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1]); n = set()
if p.exists():
    for line in p.read_text(encoding="utf-8").splitlines():
        try: r = json.loads(line)
        except ValueError: continue
        if r.get("http_status") not in (0, 502, 503, 504): n.add((r["dataset"], r["query"], r["mode"]))
print(len(n))
EOF
}

log "=== Début DAB : ${#MODELS[@]} modèles, $TOTAL réponses chacun (questions × 2 modes)"
for entry in "${MODELS[@]}"; do
  label="${entry%%:*}"; model="${entry#*:}"
  file="evaluation/results/external/dab-$label.jsonl"
  for try in $(seq 1 "$MAX_TRIES"); do
    n=$(count_done "$file")
    if [ "$n" -ge "$TOTAL" ]; then log "$model : terminé ($n/$TOTAL)"; break; fi
    log "$model : essai $try, reprise à $n/$TOTAL"
    ensure_services; unload_all
    python3 evaluation/external/run_external.py dab --provider ollama --model "$model" --label "$label" --no-restore 2>&1 | tee -a "$LOG"
    sleep 10
  done
  unload_all
done

log "=== Fin. Résumé :"
for entry in "${MODELS[@]}"; do label="${entry%%:*}"; log "  $label : $(count_done "evaluation/results/external/dab-$label.jsonl")/$TOTAL"; done

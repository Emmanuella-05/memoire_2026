#!/usr/bin/env bash
# Évaluation de DataTalk (32 questions) sur tous les modèles Ollama locaux, l'un après l'autre.
#
#   bash evaluation/run_local_models.sh            # lance ou REPREND là où ça s'est arrêté
#   bash evaluation/run_local_models.sh --restart  # repart de zéro
#
# Points de reprise :
#   - chaque réponse est écrite dans evaluation/results/<label>.jsonl dès qu'elle arrive ;
#   - à la relance, run_eval.py saute les questions déjà traitées (sauf les pannes Ollama, refaites) ;
#   - un modèle terminé (32 questions) est sauté entièrement.
# Mémoire : un seul modèle chargé à la fois (déchargé avant le suivant), du plus léger au plus lourd.
set -u
cd "$(dirname "$0")/.."

OLLAMA=/opt/homebrew/bin/ollama
LOG=evaluation/results/run_local_models${SUFFIX:-}.log
MAX_TRIES=4                       # relances automatiques par modèle (après un plantage)
RESTART_FLAG="${1:-}"

# label : modèle
MODELS=(
  "qwen2.5-7b:qwen2.5:7b"
  "llama3.1-8b:llama3.1:8b"
  "ministral-3-8b:ministral-3:8b"
  "qwen2.5-14b:qwen2.5:14b"
)

mkdir -p evaluation/results
log() { echo "[$(date '+%H:%M:%S')] $*" | tee -a "$LOG"; }

ensure_services() {
  if ! curl -sf http://localhost:11434/api/version >/dev/null; then
    log "Ollama arrêté : redémarrage"
    nohup "$OLLAMA" serve >/dev/null 2>&1 &
    sleep 5
  fi
  if ! curl -sf http://localhost:8000/llm/settings >/dev/null; then
    log "Backend arrêté : docker compose up -d"
    docker compose up -d >/dev/null 2>&1
    for _ in $(seq 1 60); do curl -sf http://localhost:8000/llm/settings >/dev/null && break; sleep 3; done
  fi
  # la base « zahan » ne doit pas être utilisée
  curl -s -X PATCH http://localhost:8000/sources/zahan -H 'Content-Type: application/json' \
       -d '{"enabled":false}' >/dev/null 2>&1 || true
}

unload_all() {
  for m in $("$OLLAMA" ps 2>/dev/null | awk 'NR>1 {print $1}'); do "$OLLAMA" stop "$m" >/dev/null 2>&1; done
}

count_done() {   # nombre de réponses valides (hors pannes 0/502/503/504)
  python3 - "$1" <<'EOF'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1]); n = set()
if p.exists():
    for line in p.read_text(encoding="utf-8").splitlines():
        try: r = json.loads(line)
        except ValueError: continue
        if r.get("http_status") not in (0, 502, 503, 504): n.add(r["id"])
print(len(n))
EOF
}

TOTAL=$(python3 -c "import sys; sys.path.insert(0,'evaluation'); from benchmark import ITEMS; print(len(ITEMS))")
log "=== Début : ${#MODELS[@]} modèles, $TOTAL questions chacun"

for entry in "${MODELS[@]}"; do
  label="${entry%%:*}${SUFFIX:-}"; model="${entry#*:}"
  file="evaluation/results/$label.jsonl"
  [ "$RESTART_FLAG" = "--restart" ] && rm -f "$file"
  for try in $(seq 1 "$MAX_TRIES"); do
    done_n=$(count_done "$file")
    if [ "$done_n" -ge "$TOTAL" ]; then log "$model : terminé ($done_n/$TOTAL)"; break; fi
    log "$model : essai $try, reprise à $done_n/$TOTAL"
    ensure_services
    unload_all
    python3 evaluation/run_eval.py --label "$label" --provider ollama --model "$model" 2>&1 | tee -a "$LOG"
    sleep 10
  done
  unload_all
done

log "=== Fin. Résumé :"
for entry in "${MODELS[@]}"; do
  label="${entry%%:*}${SUFFIX:-}"; log "  $label : $(count_done "evaluation/results/$label.jsonl")/$TOTAL"
done

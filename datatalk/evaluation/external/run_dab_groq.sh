#!/usr/bin/env bash
# DAB, mode humain (31 questions), avec Groq openai/gpt-oss-120b en offre GRATUITE (200 000 tokens par jour).
#
#   bash evaluation/external/run_dab_groq.sh       # lance ou REPREND ; s'arrête seul quand les 31 réponses sont faites
#
# Fonctionnement : un « passage » pose les questions restantes jusqu'à épuisement du quota du jour (3 pannes du
# LLM de suite), puis l'application est remise dans l'état où elle était JUSTE AVANT le passage (photo du dossier
# data/ prise à chaque passage). Nouvelle tentative toutes les 2 heures jusqu'à la fin.
# Résultats : evaluation/results/external/dab-gpt-oss-120b.jsonl (une ligne par réponse, écrite aussitôt).
set -u
cd "$(dirname "$0")/../.."

LABEL=gpt-oss-120b${SUFFIX:-}
MODEL=openai/gpt-oss-120b
FILE=evaluation/results/external/dab-$LABEL.jsonl
LOG=evaluation/results/external/run_dab_groq${SUFFIX:-}.log
WAIT_S=7200                  # entre deux passages
MAX_PASSES=60                # garde-fou : environ 5 jours
mkdir -p evaluation/results/external ../sauvegardes
log() { echo "[$(date '+%d/%m %H:%M:%S')] $*" | tee -a "$LOG"; }

TOTAL=$(python3 -c "
from pathlib import Path
D=Path('../datasets_recherche/DataAgentBench')
print(sum(len(list((D/f'query_{d}').glob('query*/query.json'))) for d in ['bookreview','googlelocal','agnews','civic_unstructured','krama']))")
count_done() {
  python3 - "$FILE" <<'EOF'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1]); n = set()
if p.exists():
    for line in p.read_text(encoding="utf-8").splitlines():
        try: r = json.loads(line)
        except ValueError: continue
        if r.get("mode") == "humain" and r.get("http_status") not in (0, 502, 503, 504): n.add(r["query"] + r["dataset"])
print(len(n))
EOF
}

SNAP=""
restore() {
  if [ -n "$SNAP" ]; then
    log "Remise en place de l'état d'avant le passage ($SNAP)"
    python3 evaluation/external/run_external.py restore --from "$SNAP" 2>&1 | tee -a "$LOG"
    SNAP=""
  fi
}
trap restore EXIT

log "=== DAB mode humain avec $MODEL (Groq, gratuit) : $TOTAL questions"
for pass in $(seq 1 "$MAX_PASSES"); do
  n=$(count_done)
  if [ "$n" -ge "$TOTAL" ]; then log "Terminé : $n/$TOTAL"; break; fi
  if ! curl -sf http://localhost:8000/sources >/dev/null; then
    log "Backend arrêté : docker compose up -d"
    docker compose up -d >/dev/null 2>&1
    for _ in $(seq 1 60); do curl -sf http://localhost:8000/sources >/dev/null && break; sleep 3; done
  fi
  SNAP="../sauvegardes/pendant_DAB_groq_$(date +%Y%m%d_%H%M%S)/data"
  mkdir -p "$(dirname "$SNAP")" && cp -Rp data "$SNAP"
  log "Passage $pass : reprise à $n/$TOTAL (photo de l'état : $SNAP)"
  python3 evaluation/external/run_external.py dab --provider groq --model "$MODEL" --label "$LABEL" \
          --modes humain --no-restore 2>&1 | tee -a "$LOG"
  restore
  n=$(count_done)
  log "Après le passage $pass : $n/$TOTAL"
  [ "$n" -ge "$TOTAL" ] && { log "Terminé : $n/$TOTAL"; break; }
  log "Quota du jour épuisé ou panne : nouvelle tentative dans $((WAIT_S / 60)) min"
  sleep "$WAIT_S"
done
log "=== Fin : $(count_done)/$TOTAL"

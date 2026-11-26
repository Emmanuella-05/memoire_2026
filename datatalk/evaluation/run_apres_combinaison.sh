#!/usr/bin/env bash
# Mesure « après » l'étape de combinaison : Maison Nova (4 modèles locaux), puis DAB mode humain (Groq).
# Relançable : chaque script reprend là où il s'était arrêté.
cd "$(dirname "$0")/.."
export SUFFIX=-v2
bash evaluation/run_local_models.sh
bash evaluation/external/run_dab_groq.sh

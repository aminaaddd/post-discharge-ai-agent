#!/bin/bash
# The daily round WITHOUT opening anything: Pi runs the coordinator, writes the summary, and stops.
#   bash tournee_auto.sh                 (today)
#   bash tournee_auto.sh 2026-12-22      (another day)
# The summary is also saved in data/tournee_<day>.txt
# To run it every morning by itself on Windows: see README (Task Scheduler).
cd "$(dirname "$0")"
DAY="${1:-$(date +%F)}"
mkdir -p data
SUIVI_TODAY="$DAY" pi -a -p --no-builtin-tools --provider ollama --model "${MODEL:-qwen2.5:7b}" \
   --system-prompt "$(cat harness/pi_coordinateur.md)" "Do the daily round of $DAY." < /dev/null | tee "data/tournee_$DAY.txt"
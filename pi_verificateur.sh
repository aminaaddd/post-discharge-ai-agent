#!/bin/bash
# Chat with the CHECKER agent in Pi (it can read, never propose):   bash pi_verificateur.sh
cd "$(dirname "$0")"
pi -a --no-builtin-tools --exclude-tools "mcp__suivi__proposer" --provider ollama --model "${MODEL:-qwen2.5:7b}" \
   --system-prompt "$(cat harness/pi_verificateur.md)" "$@"

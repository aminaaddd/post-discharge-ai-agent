#!/bin/bash
# Chat with the COORDINATOR agent in Pi (Git Bash):   bash pi_coordinateur.sh
# Pi = a small agent harness: no coding tools here (--no-builtin-tools), only our MCP servers (.pi/mcp.json).
# Change the model:   MODEL=qwen2.5:3b bash pi_coordinateur.sh
cd "$(dirname "$0")"
pi -a --no-builtin-tools --provider ollama --model "${MODEL:-qwen2.5:7b}" \
   --system-prompt "$(cat harness/pi_coordinateur.md)" "$@"

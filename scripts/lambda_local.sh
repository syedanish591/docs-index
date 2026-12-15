#!/usr/bin/env bash
# Run build/package in the Lambda emulator (arm64) on http://localhost:9000 and print the REPORT
# lines. Reads GEMINI_API_KEY / GROQ_API_KEY from your environment if set. Touches nothing in AWS.
#   scripts/lambda_local.sh start | stop
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=docs-index-lambda-local
case "${1:-start}" in
  start)
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker run -d --name "$NAME" --platform linux/arm64 -p 9000:8080 --read-only --tmpfs /tmp \
      -v "$PWD/build/package:/var/task:ro" \
      -e ASSETS_DIR=/var/task/assets -e VISITOR_SALT=local-emulator-salt \
      -e LLM_PROVIDERS='["gemini","groq"]' -e GEMINI_MIN_INTERVAL_SECONDS=0 -e GROQ_MIN_INTERVAL_SECONDS=0 \
      -e LLM_TIMEOUT_SECONDS=20 -e LLM_MAX_ATTEMPTS=2 \
      -e GEMINI_API_KEY -e GROQ_API_KEY \
      "${LAMBDA_MEMORY_ENV:-public.ecr.aws/lambda/python:3.12-arm64}" docs_index.demo.handler.handler
    ;;
  stop) docker rm -f "$NAME" ;;
esac

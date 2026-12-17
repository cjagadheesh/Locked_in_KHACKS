#!/bin/sh
# Opt in to Sydney scoring for this API process only. Set RETRACE_API_KEY
# in the environment to use bank service mode instead of local demo personas.
set -eu
cd "$(dirname "$0")/.."
export AWS_PROFILE="${AWS_PROFILE:-retrace}"
export RETRACE_LAMBDA_REGION="${RETRACE_LAMBDA_REGION:-ap-southeast-2}"
export RETRACE_LAMBDA_FUNCTION="${RETRACE_LAMBDA_FUNCTION:-retrace-decide}"
exec .venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port 8001 "$@"

#!/bin/sh
# Builds build/sudhaar-decide.zip for Python 3.12 on x86_64. Downloads wheels; deploys nothing.
set -eu
cd "$(dirname "$0")/.."
out=build/lambda
rm -rf "$out" build/sudhaar-decide.zip
mkdir -p "$out/artifacts"
.venv/bin/pip install --quiet --target "$out" --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 \
  --python-version 3.12 --only-binary=:all: -r requirements.txt
cp -r core policies "$out/"
cp lambda/handler.py "$out/"
for f in credit_ebm.joblib fraud_ebm.joblib credit_xgb.json credit_manifest.json fraud_manifest.json \
         credit_xgb_manifest.json credit_policy.json fraud_policy.json; do
  cp "artifacts/$f" "$out/artifacts/"
done
find "$out" -name __pycache__ -type d -prune -exec rm -rf {} +
(cd "$out" && zip -qr ../sudhaar-decide.zip .)
du -sh "$out" build/sudhaar-decide.zip

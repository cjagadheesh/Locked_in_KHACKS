#!/bin/sh
# Builds build/retrace-decide.zip for Python 3.12 on x86_64. Downloads wheels; deploys nothing.
set -eu
cd "$(dirname "$0")/.."
out=build/lambda
rm -rf "$out" build/retrace-decide.zip
mkdir -p "$out/artifacts"
.venv/bin/pip install --quiet --target "$out" --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 \
  --python-version 3.12 --only-binary=:all: -r requirements.txt

# Trim to Lambda's unzipped limit. interpret ships native libraries for every platform: keep linux x64 only.
find "$out/interpret/root/bld/lib" -type f -name 'libebm_*' ! -name libebm_linux_x64.so -delete
# numpy.testing imports numpy._core.tests._natype at run time, so that one module stays
find "$out" -type d \( -name tests -o -name __pycache__ -o -name include \) ! -path "$out/numpy/_core/tests" \
  -prune -exec rm -rf {} +
find "$out/numpy/_core/tests" -mindepth 1 ! -name _natype.py ! -name __init__.py -exec rm -rf {} +
find "$out" -type f \( -name '*.pyi' -o -name '*.pxd' -o -name '*.pyx' \) -delete
rm -rf "$out/bin"

cp -r core policies "$out/"
cp lambda/handler.py "$out/"
for f in credit_ebm.joblib fraud_ebm.joblib credit_xgb.json credit_manifest.json fraud_manifest.json \
         credit_xgb_manifest.json credit_policy.json fraud_policy.json; do
  cp "artifacts/$f" "$out/artifacts/"
done
find "$out" -name __pycache__ -type d -prune -exec rm -rf {} +
(cd "$out" && zip -qr ../retrace-decide.zip .)

# Size gate (plan 16.6: split the function above 245 MB; AWS refuses more than 262144000 bytes unzipped)
unzipped=$(find "$out" -type f -printf '%s\n' | awk '{s += $1} END {print s}')
zipped=$(stat -c %s build/retrace-decide.zip)
echo "unzipped $unzipped bytes, zipped $zipped bytes"
[ "$unzipped" -le 256901120 ] || { echo "FAIL: over 245 MiB unzipped" >&2; exit 1; }
[ "$zipped" -le 52428800 ] || echo "note: over 50 MB zipped, so it must be uploaded through S3"

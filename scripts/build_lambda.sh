#!/usr/bin/env bash
# Build the AWS Lambda package (arm64, Python 3.12) into build/lambda.zip.
#
#   scripts/build_lambda.sh            # needs Docker, uv, and build/assets from build_demo_assets.py
#
# Dependencies are installed inside the official Lambda base image so the compiled wheels match the
# runtime (Amazon Linux 2023, aarch64). Nothing here touches AWS.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="public.ecr.aws/lambda/python:3.12-arm64"
LIMIT_BYTES=262144000  # Lambda: 250 MiB unzipped, function and layers together
MARGIN_BYTES=31457280  # we insist on 30 MiB of headroom so a dependency update cannot break deploys
PKG=build/package

[ -f build/assets/index.db ] || { echo "run scripts/build_demo_assets.py first" >&2; exit 1; }
rm -rf "$PKG" build/lambda.zip
mkdir -p "$PKG"

uv export --locked --no-emit-project --no-hashes --only-group lambda -o build/requirements-lambda.txt >/dev/null
# Run as the calling user so the files it writes are ours to trim (CI runners are Linux: root-owned
# files from the container could not be deleted afterwards).
RUN_AS=(--user "$(id -u):$(id -g)" -e HOME=/tmp -e PIP_CACHE_DIR=/tmp/pip-cache)
docker run --rm --platform linux/arm64 "${RUN_AS[@]}" --entrypoint /bin/bash \
  -v "$PWD/build:/work" "$IMAGE" -c \
  "pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --target /work/package -r /work/requirements-lambda.txt"

cp -R src/docs_index "$PKG/docs_index"
cp -R build/assets "$PKG/assets"

# Trim what the app never imports at run time (measured in ADR 0012). Order matters little.
find "$PKG" -type d \( -name tests -o -name test -o -name testing -o -name __pycache__ \) \
  -not -path "$PKG/numpy/testing" -prune -exec rm -rf {} +
rm -rf "$PKG/hf_xet" "$PKG"/hf_xet-*.dist-info "$PKG/bin" \
  "$PKG/onnxruntime/tools" "$PKG/onnxruntime/quantization" "$PKG/onnxruntime/transformers" \
  "$PKG/onnxruntime/datasets" "$PKG/numpy/f2py" "$PKG/numpy/_pyinstaller"
rm -rf "$PKG/PIL" "$PKG/pillow.libs" "$PKG"/pillow-*.dist-info   # replaced by a stub below
rm -rf "$PKG/google" "$PKG"/protobuf-*.dist-info                   # onnxruntime does not need it to run
rm -rf "$PKG/numpy/polynomial" "$PKG/numpy/ma" "$PKG/numpy/random"
rm -f "$PKG"/yaml/_yaml*.so                                         # PyYAML falls back to pure Python
cp -R scripts/lambda_stubs/PIL "$PKG/PIL"
find "$PKG" -name '*.pyi' -delete

# Compile once here: /var/task is read-only, so Python could not cache bytecode at run time.
docker run --rm --platform linux/arm64 "${RUN_AS[@]}" --entrypoint /bin/bash \
  -v "$PWD/build:/work" "$IMAGE" -c \
  "python -m compileall -q -j 0 /work/package >/dev/null"

(cd "$PKG" && zip -q -r -X -9 ../lambda.zip .)

# True byte count of the files (du would count disk blocks and overstate it).
UNZIPPED=$(python3 -c "import os,sys;print(sum(os.path.getsize(os.path.join(d,f)) for d,_,fs in os.walk(sys.argv[1]) for f in fs))" "$PKG")
ZIPPED=$(wc -c < build/lambda.zip | tr -d ' ')
echo "unzipped: $UNZIPPED bytes ($((UNZIPPED / 1048576)) MiB)   zip: $ZIPPED bytes ($((ZIPPED / 1048576)) MiB)"
echo "headroom under the limit: $(( (LIMIT_BYTES - UNZIPPED) / 1048576 )) MiB"
if [ "$UNZIPPED" -gt $((LIMIT_BYTES - MARGIN_BYTES)) ]; then
  echo "error: package leaves under 30 MiB below Lambda's 250 MiB unzipped limit" >&2
  exit 1
fi

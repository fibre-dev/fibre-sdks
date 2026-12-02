#!/bin/sh
# Generate src/fibre/_generated/api.py (the API's shapes as TypedDicts) from the OpenAPI spec the TypeScript SDK
# builds from, so the two SDKs read the same spec. Needs datamodel-code-generator (a dev tool, not a dependency).
set -eu
cd "$(dirname "$0")/.."
datamodel-codegen --input ../typescript/spec/openapi.json --input-file-type openapi \
  --output-model-type typing.TypedDict --target-python-version 3.11 --use-standard-collections \
  --use-union-operator --use-schema-description --disable-timestamp --formatters black isort \
  --output src/fibre/_generated/api.py

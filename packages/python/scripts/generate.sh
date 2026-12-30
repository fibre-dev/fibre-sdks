#!/bin/sh
# Generate src/fibre/_generated/api.py (the API's shapes as TypedDicts) from the OpenAPI spec the TypeScript SDK
# builds from, so the two SDKs read the same spec. Needs datamodel-code-generator (a dev tool, not a dependency).
set -eu
cd "$(dirname "$0")/.."
datamodel-codegen --input ../typescript/spec/openapi.json --input-file-type openapi \
  --output-model-type typing.TypedDict --target-python-version 3.11 --use-standard-collections \
  --use-union-operator --use-schema-description --disable-timestamp --formatters black isort \
  --output src/fibre/_generated/api.py
# A shape that takes no other keys comes out with PEP 728's closed=True, which needs typing_extensions. The SDK depends
# on its HTTP client alone, so those stay plain TypedDicts from the standard library.
python3 - <<'PY'
from pathlib import Path

p = Path("src/fibre/_generated/api.py")
t = p.read_text()
t = t.replace("(TypedDict, closed=True)", "(TypedDict)")
t = t.replace(
    "from typing import Any, Literal, NotRequired, TypeAlias\n\nfrom typing_extensions import TypedDict\n",
    "from typing import Any, Literal, NotRequired, TypeAlias, TypedDict\n",
)
assert "typing_extensions" not in t and "closed=" not in t, "the generated file still needs typing_extensions"
p.write_text(t)
PY

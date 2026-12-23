#!/usr/bin/env bash
# Build download/menu-whisperer.zip for the Claude app upload.
# The folder inside must be named exactly "menu-whisperer" (= the skill name).
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf dist download/menu-whisperer.zip && mkdir -p dist/stage/menu-whisperer download
cp -r SKILL.md LICENSE README.md scripts samples references dist/stage/menu-whisperer/
find dist/stage -name '__pycache__' -prune -exec rm -rf {} +
(cd dist/stage && zip -qr ../../download/menu-whisperer.zip menu-whisperer)
rm -rf dist
echo "built download/menu-whisperer.zip"

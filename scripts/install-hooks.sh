#!/bin/sh
# Point git at the repo's tracked hooks folder (scripts/git-hooks).
set -e
cd "$(dirname "$0")/.."
chmod +x scripts/git-hooks/pre-commit
git config core.hooksPath scripts/git-hooks
echo "Installed: core.hooksPath=scripts/git-hooks (pre-commit data guard active)"

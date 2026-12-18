#!/usr/bin/env bash
set -euo pipefail

package_spec=$1
expected_version=$2
smoke_root=$(mktemp -d "$RUNNER_TEMP/dsh-smoke.XXXXXX")
trap 'rm -rf "$smoke_root"' EXIT

for dsh_version in 0.2.2-rc.1 0.2.2-rc.5; do
  tooling="$smoke_root/tooling-$dsh_version"
  npm install --prefix "$tooling" --no-audit --no-fund "@deepseek-ai/dsh@$dsh_version" pnpm@11.13.1
  (
    export PATH="$tooling/node_modules/.bin:$PATH"
    export DSH_HOME="$smoke_root/dsh-home-$dsh_version"
    dsh --version
    dsh --profile publish-smoke --from-default-profile web --dump-config > /dev/null
    dsh plugin --profile publish-smoke add "$package_spec" --registry=https://registry.npmjs.org/
    manifest="$DSH_HOME/profiles/publish-smoke/node_modules/dsh-opendirector/package.json"
    installed_version=$(node -p 'require(process.argv[1]).version' "$manifest")
    if [[ "$installed_version" != "$expected_version" ]]; then
      echo "::error::DSH $dsh_version installed $installed_version, expected $expected_version."
      exit 1
    fi
    dsh --profile publish-smoke --dump-config | grep -F 'name: dsh-opendirector'
  )
done

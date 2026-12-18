set -euo pipefail

source_dir="$GITHUB_WORKSPACE/scripts/ci/native-harness"
node_dir="$RUNNER_TEMP/visual-harness-clis"
venv="$RUNNER_TEMP/visual-jiuwen"
bin="$node_dir/node_modules/.bin"

verify() {
  local dir=$1
  shift
  for cli in "$@"; do
    [[ -x "$cli" ]] || return 1
  done
  (cd "$dir" && sha256sum --check --quiet SHA256SUMS)
}

record() {
  (cd "$1" && find . -type f ! -path ./SHA256SUMS -print0 | xargs -0 sha256sum > SHA256SUMS)
}

start=$SECONDS
if [[ "$NODE_HIT" == true ]] && verify "$node_dir" "$bin"/{claude,codex,opencode,dsh,codebuddy}; then
  echo "Node CLI cache verified"
else
  echo "Installing Node CLIs (cache hit: ${NODE_HIT:-false})"
  mkdir -p "$node_dir"
  cp "$source_dir"/package{,-lock}.json "$node_dir"
  npm ci --prefix "$node_dir" --no-audit --no-fund
  record "$node_dir"
fi
echo "Node CLI preparation: $((SECONDS-start))s"

start=$SECONDS
if [[ "$PYTHON_HIT" == true ]] && verify "$venv" "$venv/bin/python" "$venv/bin/jiuwenswarm-process"; then
  echo "JiuwenSwarm cache verified"
else
  echo "Installing JiuwenSwarm (cache hit: ${PYTHON_HIT:-false})"
  python -m pip install --target "$RUNNER_TEMP/uv-tool" uv==0.9.18
  uv="$RUNNER_TEMP/uv-tool/bin/uv"
  "$uv" venv --clear --python "$(command -v python)" "$venv"
  "$uv" pip sync --python "$venv/bin/python" "$source_dir/requirements.lock"
  "$uv" pip check --python "$venv/bin/python"
  record "$venv"
fi
echo "JiuwenSwarm preparation: $((SECONDS-start))s"

mkdir -p "$RUNNER_TEMP/visual-bin"
ln -s "$venv/bin/jiuwenswarm-process" "$RUNNER_TEMP/visual-bin/jiuwenswarm-process"
echo "$RUNNER_TEMP/visual-bin" >> "$GITHUB_PATH"
echo "$bin" >> "$GITHUB_PATH"

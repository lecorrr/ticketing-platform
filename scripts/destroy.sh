#!/bin/sh
# Gives back all the disk and memory this project has taken: containers, data, images, the virtual
# environment, the browser for the tests. The folder stays with .env in it. Works without .env too.
set -eu
cd "$(dirname "$0")/.."
. scripts/settings.sh

environment=demo
[ ! -f .env ] || environment=$(setting TICKETING_ENVIRONMENT)
if [ "$environment" != demo ]; then
    echo "FAILED: this is no demo but $environment, and its backups would go as well" >&2
    exit 1
fi

for project in ticketing ticketing-test; do
    mine=label=com.docker.compose.project=$project
    docker ps --all --quiet --filter "$mine" | xargs -r docker rm --force --volumes > /dev/null
    docker volume ls --quiet --filter "$mine" | xargs -r docker volume rm > /dev/null
    docker network ls --quiet --filter "$mine" | xargs -r docker network rm > /dev/null
done

for image in ticketing-platform ticketing-web ticketing-simulators; do
    docker image ls --format '{{.Repository}}:{{.Tag}}' "$image" | xargs -r docker image rm > /dev/null
done
# Other projects may use the same ones. Those that were here first stay, `make env` has noted them,
# and Docker keeps those that a container of another project uses.
sed -n 's/^ *image: \([^$]*\)$/\1/p' compose.yaml compose.demo.yaml compose.test.yaml | sort -u \
    | while read -r image; do
        if grep --quiet --no-messages --line-regexp --fixed-strings "$image" .images-before; then
            echo "Not touched, because it was here before: $image"
        else
            docker image rm "$image" > /dev/null 2>&1 || true
        fi
    done

rm -rf .venv .browsers .mypy_cache .ruff_cache .pytest_cache .hypothesis .import_linter_cache \
    mutants .coverage .coverage.* .audit.txt
find . -type d -name __pycache__ -prune -exec rm -rf {} +
echo "Gone. What was built is still in Docker's build cache, which all your projects share."
echo "This empties it: docker builder prune"

#!/bin/sh
# Puts another version into service while people go on buying:
#
#   scripts/deploy.sh 1.1.0     the images with this tag, which are here or can be pulled
#   scripts/deploy.sh --back    the version before; the schema stays as it is
#
# After every step the system works, whether the next one succeeds or not. That holds as long as
# a migration only does what the running version does not mind: docs/runbook.md, "A new version".
set -eu
cd "$(dirname "$0")/.."
. scripts/settings.sh

fail() {
    echo "FAILED: $*" >&2
    if [ "${changed:-}" ]; then
        echo "Part of the system is $TAG already. All of it back to $BEFORE: make rollback" >&2
    fi
    exit 1
}

# From the first container that is replaced, the way back is known, however this ends.
in_service() {
    [ -z "${changed:-}" ] || return 0
    changed=yes
    [ "$TAG" = "$BEFORE" ] || keep_setting PREVIOUS_TAG "$BEFORE"
    keep_setting TAG "$TAG"
}

# New containers beside the old ones, and the old ones go when the new ones answer. Until then
# they are untouched, so a version that does not start is noticed by nobody but the operator.
replace_beside() {
    service=$1
    old=$(docker compose ps --quiet "$service")
    count=$(echo "$old" | wc -w)
    [ "$count" -gt 0 ] || count=1
    if ! docker compose up --detach --no-build --no-deps --no-recreate \
        --scale "$service=$(($(echo "$old" | wc -w) + count))" \
        --wait --wait-timeout 120 "$service"
    then
        new=$(docker compose ps --all --quiet "$service" | grep -vxF "$old" || true)
        for container in $new; do
            docker logs --tail 20 "$container" >&2 || true
            docker rm --force "$container" > /dev/null
        done
        fail "$service $TAG does not start; $service $BEFORE goes on running"
    fi
    in_service
    # shellcheck disable=SC2086
    [ -z "$old" ] || { docker stop $old && docker rm $old; } > /dev/null
}

# For those that may exist only once. Their work waits in RabbitMQ for the seconds this takes.
replace_in_place() {
    docker compose up --detach --no-build --no-deps --wait --wait-timeout 120 "$@" \
        || fail "$* $TAG: docker compose logs $1"
    in_service
}

contents() {
    docker image inspect --format '{{json .RootFS.Layers}}' "$1" 2> /dev/null || true
}

# The port can belong to one container only, so buyers find it closed for about a second. That
# is worth it when there are new pages or a new Caddyfile, and not for a new label.
replace_web() {
    running=$(docker compose ps --quiet web)
    image=
    [ -z "$running" ] || image=$(docker inspect --format '{{.Image}}' "$running")
    if [ -n "$image" ] && [ "$(contents "$image")" = "$(contents "${REGISTRY}ticketing-web:$TAG")" ]; then
        echo "   the pages and the proxy have not changed"
        return
    fi
    replace_in_place web
}

step() {
    echo "== $*"
}

[ $# -eq 1 ] || fail "which version? scripts/deploy.sh 1.1.0, or scripts/deploy.sh --back"
[ -f .env ] || fail "there is no .env here"
BEFORE=$(setting TAG)
REGISTRY=$(setting REGISTRY)
if [ "$1" = --back ]; then
    TAG=$(setting PREVIOUS_TAG)
    [ -n "$TAG" ] || fail "nothing to go back to: this is the first version here"
else
    TAG=$1
fi
export TAG
for image in ticketing-platform ticketing-web; do
    docker image inspect "$REGISTRY$image:$TAG" > /dev/null 2>&1 \
        || docker pull --quiet "$REGISTRY$image:$TAG" || fail "there is no image $image:$TAG"
done
started=$(date +%s)
echo "$BEFORE -> $TAG"

if [ "$1" = --back ]; then
    # In the other order: first those that ask, then those that would no longer understand.
    step "web processes"; replace_beside api
    step "pages and proxy"; replace_web
    step "relay and scheduler"; replace_in_place relay scheduler
    step "workers"; replace_beside worker; replace_in_place courier cashier
else
    step "schema"
    docker compose run --rm --no-deps --no-TTY migrate \
        || fail "the schema could not be changed; $BEFORE goes on running"
    # Whoever does the work first, so that nothing is asked for that nobody understands.
    step "workers"; replace_beside worker; replace_in_place courier cashier
    step "relay and scheduler"; replace_in_place relay scheduler
    step "web processes"; replace_beside api
    step "pages and proxy"; replace_web
fi

echo "$TAG is in service after $(($(date +%s) - started)) s. Back again: make rollback"

#!/bin/sh
# Copies settings from standard input to standard output and puts 32 random bytes behind every name
# that has no value yet: sh scripts/new-env.sh < .env.example > .env
set -eu

while IFS= read -r line; do
    case "$line" in
        '#'*) printf '%s\n' "$line" ;;
        *=) printf '%s%s\n' "$line" "$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')" ;;
        *) printf '%s\n' "$line" ;;
    esac
done

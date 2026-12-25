# shellcheck shell=sh
# For the scripts beside it: reading and changing .env.

setting() {
    sed -n "s/^$1=//p" .env
}

# The file has passwords in it, so the new one is nobody else's to read either.
keep_setting() {
    (umask 077 && { grep -v "^$1=" .env; echo "$1=$2"; } > .env.new)
    mv .env.new .env
}

#!/bin/sh
set -eu
umask 077
HERE=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd)
exec "$HERE/runtime-python/bin/python3" -I -B -X utf8 "$HERE/app/desktop.py"

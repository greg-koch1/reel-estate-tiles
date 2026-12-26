#!/bin/sh
# From WSL: copy this folder to the PC's own drive and run a step there with the Windows Python, e.g.  aerial/win.sh aerial.setup
# The copy lets a long step keep going when WSL is shut down.
set -e
here=$(cd "$(dirname "$0")" && pwd)
home=$(wslpath "$(cd /mnt/c && cmd.exe /d /c 'echo %USERPROFILE%' 2>/dev/null | tr -d '\r')")
base="$home/topotrout-aerial"
mkdir -p "$base/code/aerial"
(cd "$here" && tar cf - --exclude=__pycache__ .) | (cd "$base/code/aerial" && tar xf -)
cd "$base/code"
exec "$base/venv/Scripts/python.exe" -m "$@"

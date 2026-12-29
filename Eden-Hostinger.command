#!/bin/zsh
set -eu
umask 077
cd -- "${0:A:h}"
source ./console/python.zsh
exec "$eden_python" -m console.server --launch --open --hostinger

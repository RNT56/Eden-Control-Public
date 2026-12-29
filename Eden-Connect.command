#!/bin/zsh
set -eu
umask 077
cd -- "${0:A:h}"
source ./console/python.zsh
"$eden_python" -m deploy.servers connect
exec "$eden_python" -m console.server --launch --open

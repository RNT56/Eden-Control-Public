# Sourced by the Mac launchers after switching to the trusted project directory.
for eden_python in python3.13 python3.12 python3.11 python3.10 python3 /opt/homebrew/bin/python3; do
  if command -v "$eden_python" >/dev/null 2>&1 && "$eden_python" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    return 0
  fi
done
print -u2 'Eden Control requires Python 3.10 or later.'
exit 1

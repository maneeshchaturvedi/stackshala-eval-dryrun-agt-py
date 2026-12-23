#!/bin/sh
set -eu
cmd="${1:-}"
case "$cmd" in
  build)   python3 -m py_compile agent_server.py ;;
  migrate) exec python3 agent_server.py migrate ;;
  test)    exec python3 agent_server.py test ;;
  serve)   exec python3 agent_server.py serve ;;
  *)       echo "Usage: ./run.sh {build|migrate|test|serve}" >&2; exit 2 ;;
esac

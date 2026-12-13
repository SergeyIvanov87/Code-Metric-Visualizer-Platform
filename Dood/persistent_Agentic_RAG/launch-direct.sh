#!/bin/sh
set -eu

# Add the direct-socket override last so it applies to the controller selected
# by the bundled Compose file or by the caller's custom Compose files.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
COMPOSE_FILE="${COMPOSE_FILE:-$HERE/compose.yaml}${COMPOSE_PATH_SEPARATOR:-:}$HERE/compose.direct.yaml"
export COMPOSE_FILE

# Pass the requested command to the normal launcher. It handles building,
# starting, viewing logs, and stopping the same controller image.
exec "$HERE/launch.sh" "$@"

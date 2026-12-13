#!/usr/bin/env bash

# USAGE: create_cube.sh </full/path/to/recipe.yml> [extra args]
#        Recipes _inside_ this repository can be given as a relative path.
#        Any arguments after the recipe are passed through, as-is, to
#        create_cube.py inside the container (e.g. --store --s3-prefix foo).

BASE_DIR="$(dirname "${0}")"
BASE_DIR="$(realpath "$BASE_DIR")"

if [[ $# -lt 1 ]]; then
  echo "USAGE: $0 </full/path/to/recipe.yml> [extra args]"
  exit 1
fi

RECIPE="$1"
shift # whatever is left is passed on to create_cube.py

# Ensure --output-dir is not passed. --output-dir is a valid argument to
# create_cube.py when you run it directly on the command line. But here
# we will run it inside a Docker container. The Dockerfile fixes --output
# at /output. A second --output-dir would override that location, causing
# the cube to end up in no man's land inside the container and disappear
# once the container exits.
for arg in "$@"; do
  case "$arg" in
    --output-dir|--output-dir=*)
      echo "--output-dir is fixed at /output inside the container. Do not pass it."
      echo "Set the host location with CUBE_OUTPUT_DIR in .env instead."
      exit 1
      ;;
  esac
done

if [[ ! -f "${RECIPE}" ]]; then
  if [[ -f "${BASE_DIR}/${RECIPE}" ]]; then
    RECIPE="${BASE_DIR}/${RECIPE}"
  else
    echo "No such file: $RECIPE"
    exit 1
  fi
fi
RECIPE="$(realpath "$RECIPE")"  # resolve to absolute path before we change directory

if [[ ! -f "${BASE_DIR}/.env" ]]; then
  echo "Missing .env file. Copy env.template to .env first"
  exit 1
fi

if [[ ! -f "${BASE_DIR}/app.env" ]]; then
  echo "WARNING: app.env not found. Cube generation may fail without it."
  echo "Copy app.env.template to app.env first. Waiting for three seconds ..."
  sleep 3
fi

# Run from the repo so docker compose finds docker-compose.yml, .env and app.env.
cd "$BASE_DIR" || exit 1

echo "Starting container"
docker compose run --rm \
    --user "$(id -u):$(id -g)" \
    -v "$RECIPE:/recipe.yaml:ro" \
    cubing_engine "$@"
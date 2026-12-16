#!/usr/bin/env python
"""Generate a data cube from a recipe file.

    create_cube.py RECIPE --output-dir DIR [--max-workers N]
                   [--store --s3-prefix PREFIX [--s3-bucket B] [--s3-endpoint URL]]

The recipe is a YAML file in the BmC recipe format (see config/template_recipe.yaml
in the BmC repository).

The recipe does not decide where the cube is written. --output-dir replaces any
base_dir or paths.base_dir in the recipe, and the cube ends up in
DIR/<cube_name>. For that reason cube_name (and dataset_name, if present) must be
a plain name, not a path. The Docker image passes --output-dir /output itself.

With --store the finished cube is also uploaded to S3: every asset listed in the
STAC item is sent as an individual object and the item's hrefs are rewritten to
point at those objects. The bucket comes from --s3-bucket or the S3_BUCKET
environment variable; --s3-prefix (required when storing) places the cube under a
key prefix. AWS credentials are read from the environment the usual way
(AWS_ACCESS_KEY_ID etc.).

Pass --no-generate to skip the engine and (re)upload a cube that already exists
at DIR/<cube_name> — useful for iterating on the S3 step without regenerating.

Credentials are read from the environment and never prompted for:
    GBIF_USER, GBIF_MAIL, GBIF_PWD    GBIF source, unless it uses local_file_path
    HDA_USER, HDA_PASSWORD            WEkEO source

Exit status: 0 on success, 1 if cube generation failed or wrote no output for
an enabled source, 2 if the invocation, recipe or credentials are invalid.
"""
import argparse
import faulthandler
import glob
import json
import logging
import os
import re
import sys
import tempfile

import yaml

EXIT_FAILED = 1
EXIT_INVALID = 2

PLAIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

CHECKED_SOURCES = ("chelsa", "gbif")
GBIF_VARS = ("GBIF_USER", "GBIF_MAIL", "GBIF_PWD")
WEKEO_VARS = ("HDA_USER", "HDA_PASSWORD")


class InvalidInput(Exception):
    pass


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="create_cube.py",
        description="Generate a data cube from a recipe file.",
    )
    parser.add_argument("recipe",
        help="path to the YAML recipe"
    )
    parser.add_argument("--output-dir",
        required=True,
        help="directory in which the cube is written; replaces base_dir from the recipe",
    )
    parser.add_argument("--max-workers",
        type=int,
        default=4,
        help="number of parallel workers (default: %(default)s)",
    )
    parser.add_argument("--generate",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="run the cubing engine; use --no-generate to upload a cube that "
             "already exists in the output directory (default: %(default)s)",
    )
    parser.add_argument("--store",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="upload the cube to S3 after generating it; the --s3-* options only "
             "apply with this (default: %(default)s)",
    )
    parser.add_argument("--s3-bucket",
        help="bucket to upload to; falls back to the S3_BUCKET environment variable",
    )
    parser.add_argument("--s3-prefix",
        help="key prefix under the bucket; required and non-empty when storing",
    )
    parser.add_argument("--s3-endpoint",
        help="S3 endpoint URL for a non-AWS store (default: AWS)",
    )
    args = parser.parse_args(argv)

    # Which --s3-* options the caller actually typed. The bucket also has an
    # environment fallback, folded in afterwards so the rest of the program sees
    # one value regardless of where it came from.
    given_s3 = [
        name
        for name, value in (
            ("--s3-bucket", args.s3_bucket),
            ("--s3-prefix", args.s3_prefix),
            ("--s3-endpoint", args.s3_endpoint),
        )
        if value is not None
    ]
    if args.s3_bucket is None:
        args.s3_bucket = os.environ.get("S3_BUCKET")

    if args.store:
        if not args.s3_bucket:
            parser.error("storing needs a bucket: pass --s3-bucket or set S3_BUCKET")
        if not args.s3_prefix:
            parser.error("storing needs a non-empty --s3-prefix")
    elif given_s3:
        parser.error("the --s3-* options only apply with --store; got " + ", ".join(given_s3))

    if not args.generate and not args.store:
        parser.error("--no-generate with --no-store leaves nothing to do")

    return args


def load_recipe(path):
    try:
        with open(path, encoding="utf-8") as f:
            recipe = yaml.safe_load(f)
    except OSError as e:
        raise InvalidInput(f"cannot read recipe: {e}")
    except yaml.YAMLError as e:
        raise InvalidInput(f"recipe is not valid YAML: {e}")
    if not isinstance(recipe, dict):
        raise InvalidInput("recipe must be a YAML mapping")
    return recipe


def check_plain_name(recipe, key, required):
    """
    The engine joins these names to the output directory, so they must not
    be able to point anywhere else (an absolute path or '..' would).
    """
    if key not in recipe and not required:
        return
    value = recipe.get(key)
    if value is None:
        raise InvalidInput(f"recipe has no '{key}'")
    if not isinstance(value, str) or not PLAIN_NAME.fullmatch(value):
        raise InvalidInput(
            f"'{key}' must be a plain name (letters, digits, '.', '_' and '-'), "
            f"got {value!r}"
        )


def modify_recipe(recipe, output_dir):
    if not output_dir:
        raise InvalidInput("--output-dir must not be empty")
    if "spatial" not in recipe:
        raise InvalidInput("recipe has no 'spatial' section")
    check_plain_name(recipe, "cube_name", required=True)
    check_plain_name(recipe, "dataset_name", required=False)

    # The engine prefers paths.base_dir over base_dir, so replace both.
    log = logging.getLogger("create_cube")
    if recipe.get("base_dir") not in (None, output_dir):
        log.warning("ignoring base_dir %r from the recipe", recipe["base_dir"])
    recipe["base_dir"] = output_dir
    paths = recipe.get("paths")
    if isinstance(paths, dict) and "base_dir" in paths:
        if paths["base_dir"] != output_dir:
            log.warning("ignoring paths.base_dir %r from the recipe", paths["base_dir"])
        paths["base_dir"] = output_dir


def source_enabled(recipe, name):
    cfg = (recipe.get("sources") or {}).get(name)
    return cfg is not None and cfg.get("enabled", True)


def read_credentials(recipe):
    """
    Collect credentials for the enabled sources. The GBIF dictionary is passed
    on to the engine. Without it the engine would fall back to an interactive prompt,
    which would hang in a container.
    """
    creds = None
    missing = []

    if source_enabled(recipe, "gbif") and not recipe["sources"]["gbif"].get("local_file_path"):
        missing += [v for v in GBIF_VARS if not os.environ.get(v)]
        creds = {v: os.environ.get(v) for v in GBIF_VARS}

    cfg = (recipe.get("sources") or {}).get("wekeo")
    if cfg and cfg.get("enabled", False):
        missing += [v for v in WEKEO_VARS if not os.environ.get(v)]

    if missing:
        raise InvalidInput("missing environment variables: " + ", ".join(missing))
    return creds


def missing_outputs(recipe, cube_dir):
    """Enabled sources for which the engine wrote no files.

    The engine writes the output of a source to a folder in cube_dir named
    after the dataset: 'chelsacube' for CHELSA, 'gbif' for GBIF. The engine
    can finish without error and still have written nothing, for example when
    it fails to find the code for a source. Folders are matched by prefix, as
    the exact names are up to the engine.
    """
    sources = recipe.get("sources") or {}
    try:
        folders = os.listdir(cube_dir)
    except FileNotFoundError:
        folders = []
    missing = []
    for name in CHECKED_SOURCES:
        cfg = sources.get(name)
        if cfg is None or not cfg.get("enabled", name == "gbif"):
            continue
        paths = [os.path.join(cube_dir, d) for d in folders if d.startswith(name)]
        if not any(files for p in paths for _, _, files in os.walk(p)):
            missing.append(name)
    return missing


def stac_items(cube_dir):
    """
    The STAC items the engine wrote, one per dataset.
    """
    return sorted(glob.glob(os.path.join(cube_dir, "meta", "STAC_assets", "*.json")))


def s3_key(cube_dir, local_path, prefix):
    """
    Key under which local_path is stored, keeping the cube's own layout:
    <prefix>/<cube_name>/<path-to-asset>.
    """
    rel = os.path.relpath(local_path, os.path.dirname(cube_dir))
    return f"{prefix.rstrip('/')}/{rel}" if prefix else rel


def upload_cube(cube_dir, bucket, prefix, endpoint, logger):
    """
    Upload the cube's assets to S3 and rewrite the STAC item hrefs to match.

    The STAC item is the manifest: each of its assets points at a file (a GBIF
    parquet) or a directory (a CHELSA Zarr store). Directories go up file by
    file, so the store stays a set of plain objects. The item itself is uploaded
    last, carrying the rewritten hrefs, so it never points at assets that have
    not landed yet.
    """
    import boto3

    client = boto3.client("s3", endpoint_url=endpoint)
    for item_path in stac_items(cube_dir):
        with open(item_path, encoding="utf-8") as f:
            item = json.load(f)
        for name, asset in item.get("assets", {}).items():
            # os.path.join leaves an already-absolute href untouched.
            local = os.path.join(os.path.dirname(item_path), asset["href"])
            if os.path.isdir(local):
                for root, _, files in os.walk(local):
                    for filename in files:
                        path = os.path.join(root, filename)
                        client.upload_file(path, bucket, s3_key(cube_dir, path, prefix))
            else:
                client.upload_file(local, bucket, s3_key(cube_dir, local, prefix))
            asset["href"] = f"s3://{bucket}/{s3_key(cube_dir, local, prefix)}"
            logger.info("uploaded asset %r", name)

        key = s3_key(cube_dir, item_path, prefix)
        client.put_object(
            Bucket=bucket, Key=key, Body=json.dumps(item, indent=2).encode("utf-8")
        )
        logger.info("uploaded STAC item to s3://%s/%s", bucket, key)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logger = logging.getLogger("create_cube")

    try:
        recipe = load_recipe(args.recipe)
        modify_recipe(recipe, args.output_dir)
        creds = read_credentials(recipe) if args.generate else None
    except InvalidInput as e:
        logger.error("%s", e)
        return EXIT_INVALID

    if args.generate:
        faulthandler.enable()

        # Imported late: it pulls in GDAL, dask and friends, which takes a while
        # and is wasted effort when the arguments turn out to be wrong.
        from bmc.cube.orchestrator.bmd import bmdCube

        # The engine reads its recipe from a file, so hand it the effective one.
        with tempfile.TemporaryDirectory() as tmp:
            effective = os.path.join(tmp, "recipe.yaml")
            with open(effective, "w", encoding="utf-8") as f:
                yaml.safe_dump(recipe, f, sort_keys=False)
            try:
                bmdCube().process_recipe(
                    recipe_file=effective,
                    recipe_path=tmp,
                    max_workers=args.max_workers,
                    logger=logger,
                    creds=creds,
                )
            except Exception:
                logger.exception("cube generation failed")
                return EXIT_FAILED

    cube_dir = os.path.join(recipe["base_dir"], recipe["cube_name"])
    missing = missing_outputs(recipe, cube_dir)
    if missing:
        logger.error("no cube output at %s (missing: %s)", cube_dir, ", ".join(missing))
        return EXIT_FAILED
    logger.info("cube at %s", cube_dir)

    if args.store:
        upload_cube(cube_dir, args.s3_bucket, args.s3_prefix, args.s3_endpoint, logger)

    return 0


if __name__ == "__main__":
    sys.exit(main())
# bmd-dataspace-utils

Python scripts and programs that run on the BMD Dataspace. The scripts and programs are wrapped in a Docker image. They
are not meant to run directly on the server but inside a Docker container.

Currently, there is just one script inside the Docker image: `create_cube.py`. Therefore, conveniently for now, that is
also the ENTRYPOINT of the Docker image. `create_cube.py` calls
the [Cubing Engine](https://github.com/Biodiversity-Meets-Data/BmC) to create a data cube (see below).

## Creating a Cube

### Using Plain Docker

```
# Root directory for cubes:
mkdir -p /full/path/to/cubes
docker run --rm --user "$(id -u):$(id -g)" \
  --env-file app.env \
  -v "/full/path/to/cubes:/output" \
  -v "/full/path/to/my-recipe.yaml:/recipe.yaml:ro" \
  ghcr.io/biodiversity-meets-data/bmd-dataspace-utils:main
```

`app.env` contains the environment variables that [create_cube.py](/create_cube.py) reads inside the container (see
[app.env.template](/app.env.template)). You can omit the `--env-file app.env` line when none are needed — for example, a
(rather useless) CHELSA-only cube that isn't uploaded to S3 needs no credentials at all. Use a tag other than `main` to
run a specific version of the bmd-dataspace-utils image.

### Using Docker Compose

Alternatively, like the BMD Dataspace itself, you can use `docker compose` and the `docker-compose.yml` file in this
repository:

```
git clone https://github.com/Biodiversity-Meets-Data/bmd-dataspace-utils.git
# or: git@github.com:Biodiversity-Meets-Data/bmd-dataspace-utils.git
cd bmd-dataspace-utils
cp env.template .env
# edit .env: set CUBE_OUTPUT_DIR to an existing directory
cp app.env.template app.env
# edit app.env: fill in the credentials and S3 settings you need
docker compose run --rm \
    --user "$(id -u):$(id -g)" \
    -v "/full/path/to/my-recipe.yaml:/recipe.yaml:ro" \
    cubing_engine
```

A few things to note about the last (`docker compose run`) command:

- This will run the `python` executable inside the Docker container as "you" (`--user "$(id -u):$(id -g)"`). This is
  necessary to give the Cubing Engine write access to CUBE_OUTPUT_DIR.
- The recipe file (`my-recipe.yaml`) may live anywhere on your filesystem, but be sure to specify its full path
  (starting with `/`), not a relative path.
- The recipe file **must** be mapped to `/recipe.yaml` inside the container (using the `-v` option, as shown above). The
  code inside the container expects the recipe file to be `/recipe.yaml`.

### Using create_cube.sh

A convenience script, [create_cube.sh](/create_cube.sh), is provided to simplify running the Cubing Engine using Docker
Compose. It basically wraps the above `docker compose` command. It takes at least one argument: the full path to the
recipe file. You can add extra arguments after the recipe file. These will be passed on, as-is, to `create_cube.py`
inside the container. An example that should run straight out of the box:

```bash
# Note the relative path to the recipe file. Recipes *inside* this repository are
# this only ones that can be specified by their relative path.
create_cube.sh examples/chelsa-only-cube/chelsa-only.yaml --no-store
```

See the next paragraph for an overview of available command line switches.

### Steering the Cube Generation Process

Running the above `docker run`, `docker compose run`, or `create_cube.sh` command with just a recipe file, while
possible, will not let you do much. As mentioned, creating a CHELSA-only cube and not uploading it to S3 can be done
with _just_ a recipe file — no `app.env` or extra command line arguments needed. In production, though, you will always 
want to send the cube to S3 storage.

Using create_cube.sh, the command line would then look like this:

```bash
create_cube.sh /path/to/my-recipe.yaml --store --s3-prefix my-test-cubes
```

The arguments following the recipe file are passed on, as-is, to [create_cube.py](/create_cube.py) inside the container.
When using plain `docker run` or `docker compose run` directly, the same extra arguments go at the very end of the
command: after the image name for `docker run`, and after `cubing_engine` for `docker compose run`.

Below is a table of all environment variables read by, and command line arguments you can pass to `create_cube.py`. The
`--output-dir` argument is a special case. It is a valid, and even required argument when running `create_cube.py`
directly on the command line. However, **do not pass it to create_cube.sh** (or `docker run` or `docker compose run`).
In that case, `create_cube.py` is run inside the Docker container. The [Dockerfile](/Dockerfile) for that container fixes
`--output-dir` at `/output` (inside the container). A second `--output-dir` would override that location, causing the
cube to end up in no man's land inside the container and disappear once the container exits.

| Setting             | Env var                 | CLI arg         | Required        |
|---------------------|-------------------------|-----------------|-----------------|
| Recipe file         | —                       | `recipe`        | yes             |
| Host output dir     | `CUBE_OUTPUT_DIR`       | —               | yes             |
| Output dir          | —                       | `--output-dir`  | yes             |
| Parallel workers    | —                       | `--max-workers` | no              |
| Upload to S3        | —                       | `--store`       | no              |
| S3 bucket           | `S3_BUCKET`             | `--s3-bucket`   | when storing    |
| S3 key prefix       | —                       | `--s3-prefix`   | when storing    |
| Non-AWS S3 endpoint | —                       | `--s3-endpoint` | no              |
| AWS access key      | `AWS_ACCESS_KEY_ID`     | —               | when storing    |
| AWS secret key      | `AWS_SECRET_ACCESS_KEY` | —               | when storing    |
| AWS region          | `AWS_DEFAULT_REGION`    | —               | when storing    |
| GBIF username       | `GBIF_USER`             | —               | when using GBIF |
| GBIF email          | `GBIF_MAIL`             | —               | when using GBIF |
| GBIF password       | `GBIF_PWD`              | —               | when using GBIF |
| Image tag           | `IMAGE_VERSION`         | —               | no              |

### Data Sources and Credentials

The cubing engine combines data from CHELSA (climate), CLMS (Copernicus land cover) and GBIF (species occurrences)
into one data cube. The sources are enabled in the recipe, and they share the grid and time axis defined there. Only
CHELSA and GBIF have been tested in this image so far. CHELSA needs no credentials. GBIF needs GBIF_USER, GBIF_MAIL and
GBIF_PWD, which you specify in `app.env`. CLMS needs a credentials file that this image does not yet provide.

## Building the Docker Image

### From the Command Line

To build the Docker image from the command line, simply run:

```
docker build -t bmd-dataspace-utils .
```

### In GitHub (GitHub Actions)

Every pull request triggers a build pipeline that runs the unit tests, builds the image and runs
a [smoke test](tests/smoke_test.sh). However, the image only gets _published_ to GitHub's container registry if you
merge or push to `main`, or if you push a git tag starting with `v`. To see the list of published images, go to
https://github.com/Biodiversity-Meets-Data/bmd-dataspace-utils/pkgs/container/bmd-dataspace-utils.

The build pipeline is specified in [.github/workflows/docker.yml](.github/workflows/docker.yml).

### Cubing Engine Version

The `BMC_REF` argument at the top of the [Dockerfile](Dockerfile) specifies which version (commit/tag/branch) of the
Cubing Engine to include in the image. To try out another commit or branch of
the [BmC repository](https://github.com/Biodiversity-Meets-Data/BmC) without editing the `Dockerfile`, run

```
docker build --build-arg BMC_REF=<commit, tag or branch> -t bmd-dataspace-utils:dev .
```

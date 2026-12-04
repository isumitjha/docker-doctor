# docker-doctor

[![CI](https://github.com/isumitjha/docker-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/isumitjha/docker-doctor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

"Cannot connect to the Docker daemon." Is it not running, is it the socket permissions, or is `DOCKER_HOST` pointing at a machine you forgot about? Why is every build on this Apple Silicon laptop so slow, and where did 40 GB of disk go? `docker-doctor` runs the handful of read-only `docker` commands you would otherwise run by hand and tells you what is wrong. It never starts, pulls, builds or removes anything.

## Install

Runs on macOS and Linux. Requires Python 3.13+ and the `docker` CLI.

```sh
uv tool install git+https://github.com/isumitjha/docker-doctor
```

## Usage

On an Apple Silicon Mac where an old shell profile still sets `DOCKER_DEFAULT_PLATFORM` and build cache has piled up:

```console
$ docker-doctor
Machine  arm64
Client   29.8.1 (darwin/arm64)
Context  desktop-linux  unix:///Users/me/.docker/run/docker.sock
Server   29.8.1 (linux/arm64) on Docker Desktop
Compose  v5.1.4 (docker compose)

Environment
  DOCKER_HOST              not set
  DOCKER_CONTEXT           not set
  DOCKER_DEFAULT_PLATFORM  linux/amd64

Disk usage
  TYPE           TOTAL  ACTIVE  SIZE     RECLAIMABLE
  Images         14     3       9.415GB  7.802GB (82%)
  Containers     3      1       1.204MB  0B (0%)
  Local Volumes  4      2       1.128GB  412.3MB (36%)
  Build Cache    212    0       13.47GB  13.47GB

Problems
  ! Build Cache: 13.47GB can be reclaimed
    Review it with `docker system df -v`, then run `docker builder prune --all`
  ! DOCKER_DEFAULT_PLATFORM=linux/amd64 makes every build and container amd64, so the arm64 server runs them under emulation
    Unset it unless you need amd64 images, and pass --platform where you do
```

On a Linux machine where the Docker service is stopped:

```console
$ docker-doctor
Machine  amd64
Client   29.8.1 (linux/amd64)
Context  default  unix:///var/run/docker.sock
Server   not reachable
Compose  v5.1.4 (docker compose)

Environment
  DOCKER_HOST              not set
  DOCKER_CONTEXT           not set
  DOCKER_DEFAULT_PLATFORM  not set

Problems
  ! Cannot reach the Docker daemon: failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the daemon is running: dial unix /var/run/docker.sock: connect: no such file or directory
    Start Docker Desktop, Colima or the docker service, or switch to a working context with `docker context use`
```

For scripts and CI, `--json` prints the same report as JSON, with the same exit codes. On the Mac above:

```console
$ docker-doctor --json | jq '{server: .server.version, problems: (.problems | length)}'
{
  "server": "29.8.1",
  "problems": 2
}
```

The object has the keys `machine`, `client`, `context`, `server`, `compose`, `environment`, `disk` and `problems`. `client` and `server` are `null` when `docker` cannot tell them, and `disk` is empty when the daemon is not reachable. Each problem is a string; when it has a second line, that line suggests a fix.

## What it checks

- **Client:** the `docker` CLI version and platform.
- **Context:** the active context and the endpoint it connects to.
- **Server:** whether the daemon answers, its version, platform and operating system. When it does not answer, the error from `docker` and the likely cause: the daemon is not running, your user cannot open the socket, or `DOCKER_HOST` or `DOCKER_CONTEXT` sends `docker` somewhere else.
- **Environment:** `DOCKER_HOST`, `DOCKER_CONTEXT` and `DOCKER_DEFAULT_PLATFORM`, and a problem when `DOCKER_HOST` and `DOCKER_CONTEXT` are both set.
- **Architecture:** a `DOCKER_DEFAULT_PLATFORM` that differs from the server's architecture, or a local Docker VM built for another architecture than this machine. Both make every container run under emulation, which is slow. An Apple Silicon Mac counts as arm64 even when Python runs under Rosetta and reports x86_64.
- **Daemon warnings:** everything the daemon reports in `docker info`, such as missing swap limit support or an unencrypted TCP socket.
- **Compose:** the version of the `docker compose` plugin and of any standalone `docker-compose` on `PATH`. A standalone Compose v1 (`docker-compose` 1.x) is a problem, because it is no longer maintained. Compose that is not installed is reported, but is not a problem.
- **Disk usage:** size and reclaimable space of images, containers, local volumes and build cache, from `docker system df`. Unused images or build cache of 10 GB or more is a problem, with the command that frees it. Volumes are never flagged, because an unused volume can still hold data you need. `docker-doctor` itself never deletes anything.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | No problems found |
| 1 | At least one problem listed under **Problems**, including an unreachable daemon |
| 2 | `docker` is not installed or not on `PATH`, or the command line is invalid |

## Privacy and safety

- `docker-doctor` only runs `docker version`, `docker context inspect`, `docker info`, `docker system df`, `docker compose version` and `docker-compose version --short`, each with a fixed argument list (no shell) and a 10-second timeout. It asks Docker for JSON and parses it, instead of scraping text. On a Mac where Python reports x86_64, it also runs `/usr/sbin/sysctl -n hw.optional.arm64` to tell Rosetta from an Intel Mac.
- `docker` and `docker-compose` are looked up only in absolute `PATH` entries and run by their full path, so a file with either name in the current folder is never run, even when `PATH` contains `.` or an empty entry.
- It never runs containers, pulls images, prunes, or changes your context or configuration, and it sends nothing anywhere except to the Docker daemon you already use.
- Of your environment, it prints only `DOCKER_HOST`, `DOCKER_CONTEXT` and `DOCKER_DEFAULT_PLATFORM`. User names and passwords in `DOCKER_HOST` and in the context's address, as in `tcp://user:secret@host:2376`, are removed before anything is printed: everything up to the last `@`, even when the password contains `@`, `/` or spaces. When an address has credentials, an error from `docker` that mentions them, or says it could not parse the address, is not shown, because it can quote part of the password.
- Control characters in what Docker reports are printed as `?`, and escaped in `--json` output, so a daemon cannot send escape sequences to your terminal.

## Development

```sh
uv sync
uv run ruff check . && uv run ruff format --check . && uv run ty check
uv run pytest
```

Tests use a stand-in `docker` script, so they run anywhere without Docker. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)

# Changelog

Notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0]

### Added

- Disk usage of images, containers, local volumes and build cache from `docker system df`, with a problem when unused images or build cache reach 10 GB.
- Docker Compose version, for the `docker compose` plugin and a standalone `docker-compose`, with a problem for the unmaintained Compose v1.
- `--json` prints the report as JSON for scripts and CI, with the same exit codes.

## [0.1.0]

### Added

- Report the Docker client and server versions, the active context and its endpoint, and this machine's CPU architecture, also when Python runs under Rosetta.
- Explain why the daemon cannot be reached: not running, permission denied on the socket, or `DOCKER_HOST` or `DOCKER_CONTEXT` pointing somewhere else.
- Flag `DOCKER_DEFAULT_PLATFORM` and local Docker VMs that make every container run under emulation.
- List the daemon's own warnings from `docker info` as problems.
- Exit codes for scripts: 0 when no problems are found, 1 when there are, 2 when `docker` is not installed or the command line is invalid.
- Read-only: only `docker version`, `docker context inspect` and `docker info` are run (plus `sysctl -n hw.optional.arm64` on a Mac where Python reports x86_64), each with a timeout. `docker` is never taken from a relative `PATH` entry such as `.`, and credentials in `DOCKER_HOST` or the context's address and control characters in Docker's answers are never printed.

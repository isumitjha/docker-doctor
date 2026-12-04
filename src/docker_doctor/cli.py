"""Diagnose a Docker setup with the docker CLI. Read-only: nothing is started, pulled or removed."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from importlib.metadata import version

TIMEOUT = 10
ENVIRONMENT = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_DEFAULT_PLATFORM")
# Docker uses Go's architecture names; platform.machine() uses the kernel's.
ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm"}
# Report columns and the `docker system df` fields they come from.
DISK = {
    "type": "Type",
    "total": "TotalCount",
    "active": "Active",
    "size": "Size",
    "reclaimable": "Reclaimable",
}
# Only images and build cache: unused volumes can still hold data someone needs.
PRUNE = {"Images": "docker image prune --all", "Build Cache": "docker builder prune --all"}
RECLAIMABLE_LIMIT = 10 * 1000**3
UNITS = {"B": 1, "kB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4, "PB": 1000**5}


def absolute_path() -> str:
    """PATH without relative entries: "." or an empty entry would run a program planted in the
    current folder, which may be an untrusted project."""
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return os.pathsep.join(filter(os.path.isabs, entries))


def run(*command: str) -> tuple[str, str]:
    """Run a read-only command; return what it printed and, if it failed, why."""
    executable = shutil.which(command[0], path=absolute_path())
    if not executable:
        return "", f"{command[0]} was not found on PATH"
    try:
        result = subprocess.run(
            [executable, *command[1:]],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        name = " ".join(command).partition(" --")[0]
        return "", f"`{name}` did not answer within {TIMEOUT} seconds"
    except OSError as exc:
        return "", str(exc)
    if result.returncode:
        return result.stdout, result.stderr.strip() or f"exit status {result.returncode}"
    return result.stdout, ""


def parse(output: str) -> dict:
    try:
        return json.loads(output) or {}
    except json.JSONDecodeError:
        return {}


def credentials(address: str) -> str:
    """The user name and password in an address such as tcp://user:secret@host:2376: everything
    between the scheme, if any, and the last @, since a password may contain @, / or spaces."""
    scheme = re.match(r"\w+://", address)
    return (address[scheme.end() :] if scheme else address).rpartition("@")[0]


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove known credentials, then any other user name or password in a URL."""
    for secret in secrets:
        text = text.replace(f"{secret}@", "")
    return re.sub(r"(\w+://)?[^\s\"@]*@", r"\1", text)


def printable(text: str) -> str:
    """Replace control characters except newlines, so the daemon cannot send escape codes to
    the terminal."""
    return "".join(char if char.isprintable() or char == "\n" else "?" for char in text)


def size(text: str) -> float:
    """Bytes in a size as docker prints it, such as `2.498GB (94%)`."""
    match = re.match(r"([\d.]+)\s*([kMGTP]?B)", text)
    return float(match[1]) * UNITS[match[2]] if match else 0


def arch(name: str) -> str:
    return ARCHITECTURES.get(name.lower(), name.lower())


def host_arch(system: str, machine: str, run: Callable[..., tuple[str, str]] = run) -> str:
    """This machine's architecture as Docker names it."""
    # An x86_64 Python under Rosetta reports x86_64 on Apple Silicon, where Docker runs arm64.
    if system == "Darwin" and machine == "x86_64":
        output, error = run("/usr/sbin/sysctl", "-n", "hw.optional.arm64")
        if not error and output.strip() == "1":
            return "arm64"
    return arch(machine)


def last_line(error: str, secrets: list[str]) -> str:
    # docker prints warnings, such as an unreadable config file, before the actual error.
    line = error.splitlines()[-1] if error else "no answer"
    # Go's URL parser quotes the part of an address it rejects, which can be a piece of a password.
    if secrets and ("parse" in line.lower() or any(secret in line for secret in secrets)):
        return "the error is not shown, as it may contain the credentials in the Docker address"
    return redact(line, secrets)


def unreachable(reason: str, environment: dict[str, str]) -> str:
    if "permission denied" in reason.lower():
        hint = (
            "Your user cannot open the Docker socket: add it to the docker group"
            " (which is equivalent to root) or use rootless Docker"
        )
    elif "DOCKER_HOST" in environment:
        hint = (
            f"DOCKER_HOST={environment['DOCKER_HOST']} replaces your active context:"
            " check that a daemon is running there, or unset it"
        )
    elif "DOCKER_CONTEXT" in environment:
        hint = (
            f"DOCKER_CONTEXT={environment['DOCKER_CONTEXT']} selects the context:"
            " check it against `docker context ls`, or unset it"
        )
    else:
        hint = (
            "Start Docker Desktop, Colima or the docker service,"
            " or switch to a working context with `docker context use`"
        )
    return f"Cannot reach the Docker daemon: {reason}\n{hint}"


def emulation_problems(host: str, server: str, endpoint: str, forced: str | None) -> list[str]:
    """Settings that make a server run containers for another CPU architecture, which is slow."""
    problems, local = [], endpoint.startswith(("unix://", "npipe://"))
    if local and server and server != host:
        problems.append(
            f"The local Docker server is {server} on this {host} machine,"
            " so every container runs under emulation\n"
            f"Recreate the Docker VM as {host}"
        )
    # When a local daemon is down, it would still run as this machine's architecture.
    native = server or (host if local else "")
    if forced and native:
        target = arch(forced.split("/")[1] if "/" in forced else forced)
        if target != native:
            problems.append(
                f"DOCKER_DEFAULT_PLATFORM={forced} makes every build and container {target},"
                f" so the {native} server runs them under emulation\n"
                f"Unset it unless you need {target} images, and pass --platform where you do"
            )
    return problems


def diagnose(machine: str) -> dict:
    host = arch(machine)
    output, error = run("docker", "version", "--format", "{{json .}}")
    versions = parse(output)
    client, server = versions.get("Client") or {}, versions.get("Server") or {}
    context = parse(run("docker", "context", "inspect", "--format", "{{json .}}")[0])
    address = context.get("Endpoints", {}).get("docker", {}).get("Host", "")
    values = {name: os.environ[name] for name in ENVIRONMENT if os.environ.get(name)}
    secrets = [secret for secret in map(credentials, [address, *values.values()]) if secret]
    environment = {name: redact(value, secrets) for name, value in values.items()}
    endpoint = redact(address, secrets)

    problems, info, disk = [], {}, []
    if "DOCKER_HOST" in environment and "DOCKER_CONTEXT" in environment:
        problems.append(
            "DOCKER_HOST and DOCKER_CONTEXT are both set\n"
            "Unset one of them so that it is clear which daemon docker talks to"
        )
    if server:
        output, error = run("docker", "info", "--format", "{{json .}}")
        info = parse(output)
        if error:
            problems.append(f"`docker info` failed: {last_line(error, secrets)}")
        for warning in info.get("Warnings") or []:
            line = " ".join(redact(warning, secrets).split())
            problems.append("Daemon: " + line.removeprefix("WARNING: "))
        output, error = run("docker", "system", "df", "--format", "{{json .}}")
        if error:
            problems.append(f"`docker system df` failed: {last_line(error, secrets)}")
        rows = filter(None, map(parse, output.splitlines()))
        disk = [{ours: str(row.get(theirs, "")) for ours, theirs in DISK.items()} for row in rows]
        for row in disk:
            if row["type"] in PRUNE and size(row["reclaimable"]) >= RECLAIMABLE_LIMIT:
                problems.append(
                    f"{row['type']}: {row['reclaimable']} can be reclaimed\n"
                    f"Review it with `docker system df -v`, then run `{PRUNE[row['type']]}`"
                )
    else:
        problems.append(unreachable(last_line(error, secrets), environment))
    forced = environment.get("DOCKER_DEFAULT_PLATFORM")
    problems += emulation_problems(host, arch(server.get("Arch", "")), endpoint, forced)
    output, error = run("docker-compose", "version", "--short")
    compose = {
        "plugin": parse(run("docker", "compose", "version", "--format", "json")[0]).get("version"),
        "standalone": None if error else output.strip() or None,
    }
    if compose["standalone"] and compose["standalone"].startswith("1."):
        problems.append(
            f"docker-compose {compose['standalone']} is Compose v1, which is no longer maintained\n"
            "Use `docker compose` (Compose v2) instead, and uninstall the old docker-compose"
        )

    return {
        "machine": host,
        "client": {
            "version": client.get("Version"),
            "platform": f"{client.get('Os')}/{client.get('Arch')}",
        }
        if client
        else None,
        "context": {"name": context.get("Name") or client.get("Context"), "endpoint": endpoint},
        "server": {
            "version": server.get("Version"),
            "platform": f"{server.get('Os')}/{server.get('Arch')}",
            "system": info.get("OperatingSystem") or None,
        }
        if server
        else None,
        "compose": compose,
        "environment": environment,
        "disk": disk,
        "problems": problems,
    }


def render(report: dict) -> str:
    client, context, server = report["client"], report["context"], report["server"]
    lines = [
        f"Machine  {report['machine']}",
        f"Client   {client['version']} ({client['platform']})" if client else "Client   unknown",
        f"Context  {context['name'] or 'unknown'}  {context['endpoint']}".rstrip(),
    ]
    if server:
        system = f" on {server['system']}" if server["system"] else ""
        lines.append(f"Server   {server['version']} ({server['platform']}){system}")
    else:
        lines.append("Server   not reachable")
    compose = report["compose"]
    found = [f"{compose['plugin']} (docker compose)"] if compose["plugin"] else []
    found += [f"{compose['standalone']} (docker-compose)"] if compose["standalone"] else []
    lines.append(f"Compose  {', '.join(found) or 'not installed'}")
    width = max(map(len, ENVIRONMENT))
    lines += ["", "Environment"] + [
        f"  {name:<{width}}  {report['environment'].get(name, 'not set')}" for name in ENVIRONMENT
    ]
    if report["disk"]:
        rows = [[column.upper() for column in DISK]]
        rows += [[row[column] for column in DISK] for row in report["disk"]]
        widths = [max(len(row[index]) for row in rows) for index in range(len(DISK))]
        lines += ["", "Disk usage"] + [
            "  " + "  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip()
            for row in rows
        ]
    lines += ["", "Problems"] + [
        "  ! " + problem.replace("\n", "\n    ") for problem in report["problems"]
    ]
    if not report["problems"]:
        lines.append("  none found")
    return printable("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="docker-doctor",
        description="Diagnose your Docker setup. Read-only: nothing is started, pulled or removed.",
        epilog="Exit status: 0 if no problems were found, 1 if there were, "
        "2 if docker is missing or the arguments are invalid.",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--version", action="version", version=version("isumitjha-docker-doctor"))
    args = parser.parse_args(argv)
    if not shutil.which("docker", path=absolute_path()):
        parser.exit(2, "docker-doctor: docker was not found on PATH\n")
    report = diagnose(host_arch(platform.system(), platform.machine()))
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

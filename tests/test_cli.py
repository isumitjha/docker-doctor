import json
import os
import platform

import pytest

from docker_doctor import cli
from docker_doctor.cli import (
    ENVIRONMENT,
    absolute_path,
    arch,
    credentials,
    diagnose,
    emulation_problems,
    host_arch,
    main,
    redact,
    size,
)

CLIENT = {"Version": "29.8.1", "Os": "darwin", "Arch": "arm64", "Context": "desktop-linux"}
SERVER = {"Version": "29.8.1", "Os": "linux", "Arch": "arm64"}
VERSION = json.dumps({"Client": CLIENT, "Server": SERVER})
CONTEXT = json.dumps(
    {"Name": "desktop-linux", "Endpoints": {"docker": {"Host": "unix:///var/run/docker.sock"}}}
)
INFO = json.dumps({"OperatingSystem": "Docker Desktop", "Warnings": None})
# As printed by `docker system df --format '{{json .}}'`: one object per line.
DF = """\
{"Active":"2","Reclaimable":"2.498GB (94%)","Size":"2.631GB","TotalCount":"6","Type":"Images"}
{"Active":"1","Reclaimable":"1.114kB (49%)","Size":"2.23kB","TotalCount":"7","Type":"Containers"}
{"Active":"0","Reclaimable":"256.5MB (100%)","Size":"256.5MB","TotalCount":"1","Type":"Local Volumes"}
{"Active":"0","Reclaimable":"158B","Size":"158B","TotalCount":"17","Type":"Build Cache"}
"""
# What docker 29 prints when nothing listens on the socket.
NOT_RUNNING = (
    "failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is"
    " correct and if the daemon is running: dial unix /var/run/docker.sock: connect: no such file"
    " or directory"
)
DOWN = (json.dumps({"Client": CLIENT, "Server": None}), NOT_RUNNING, 1)
HIDDEN = "the error is not shown, as it may contain the credentials in the Docker address"
NO_PLUGIN = ("", "docker: unknown command: docker compose", 1)

# Answers each subcommand from files named after it, and logs every call.
FAKE = """#!/bin/sh
echo "$*" >> '{dir}/calls'
[ -f '{dir}/'"$1.out" ] || {{ echo "docker: unknown command: docker $1" >&2; exit 1; }}
/bin/cat '{dir}/'"$1.out"
/bin/cat '{dir}/'"$1.err" >&2
exit "$(/bin/cat '{dir}/'"$1.code")"
"""


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    """Put a stand-in `docker` on PATH; each answer is (stdout, stderr, exit code)."""
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    script = tmp_path / "docker"
    script.write_text(FAKE.format(dir=tmp_path))
    script.chmod(0o755)

    def install(**answers):
        healthy = {
            "version": (VERSION, "", 0),
            "context": (CONTEXT, "", 0),
            "info": (INFO, "", 0),
            "system": (DF, "", 0),
            "compose": ('{"version":"v5.1.4"}', "", 0),
        }
        for command, (stdout, stderr, code) in (healthy | answers).items():
            (tmp_path / f"{command}.out").write_text(stdout)
            (tmp_path / f"{command}.err").write_text(stderr)
            (tmp_path / f"{command}.code").write_text(str(code))
        return tmp_path / "calls"

    return install


def fake_compose(directory, version):
    """A standalone `docker-compose` that only answers `version --short`."""
    script = directory / "docker-compose"
    script.write_text(f'#!/bin/sh\n[ "$*" = "version --short" ] && echo {version}\n')
    script.chmod(0o755)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("tcp://alice:s3cret@build.example.com:2376", "tcp://build.example.com:2376"),
        ("ssh://deploy@build.example.com", "ssh://build.example.com"),
        ("unix:///var/run/docker.sock", "unix:///var/run/docker.sock"),
        ("dial tcp://u:p@10.0.0.5:2375: refused", "dial tcp://10.0.0.5:2375: refused"),
        ("tcp://alice:pa/ss@127.0.0.1:9", "tcp://127.0.0.1:9"),
        ("tcp://alice:p@ss@127.0.0.1:9", "tcp://127.0.0.1:9"),
        ("alice:s3cret@127.0.0.1:9", "127.0.0.1:9"),
        ('parse "tcp://alice:p@ss@127.0.0.1:9": invalid', 'parse "tcp://127.0.0.1:9": invalid'),
    ],
)
def test_redact_removes_credentials_from_urls(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    ("address", "userinfo", "redacted"),
    [
        (
            "tcp://alice:s3cret@build.example.com:2376",
            "alice:s3cret",
            "tcp://build.example.com:2376",
        ),
        ("ssh://deploy@build.example.com", "deploy", "ssh://build.example.com"),
        ("unix:///var/run/docker.sock", "", "unix:///var/run/docker.sock"),
        ("tcp://alice:pa ss@127.0.0.1:9", "alice:pa ss", "tcp://127.0.0.1:9"),
        ("tcp://alice:pa/ss@127.0.0.1:9", "alice:pa/ss", "tcp://127.0.0.1:9"),
        ("tcp://alice:p@ss@127.0.0.1:9", "alice:p@ss", "tcp://127.0.0.1:9"),
        ("alice:s3cret@127.0.0.1:9", "alice:s3cret", "127.0.0.1:9"),
    ],
)
def test_known_credentials_are_removed_whatever_they_contain(address, userinfo, redacted):
    assert credentials(address) == userinfo
    assert redact(address, [userinfo]) == redacted
    assert redact(f'dial "{address}": refused', [userinfo]) == f'dial "{redacted}": refused'


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2.498GB (94%)", 2.498e9),
        ("1.114kB (49%)", 1114),
        ("158B", 158),
        ("2.547 GB", 2.547e9),
        ("0B", 0),
        ("", 0),
    ],
)
def test_size_reads_docker_sizes(text, expected):
    assert size(text) == pytest.approx(expected)


def test_arch_uses_docker_names():
    assert [arch(name) for name in ("x86_64", "AMD64", "aarch64", "arm64")] == [
        "amd64",
        "amd64",
        "arm64",
        "arm64",
    ]


@pytest.mark.parametrize(
    ("server", "endpoint", "forced", "expected"),
    [
        ("arm64", "unix:///var/run/docker.sock", None, []),
        ("amd64", "unix:///var/run/docker.sock", None, ["local Docker server is amd64"]),
        ("amd64", "tcp://build.example.com:2376", None, []),
        ("arm64", "unix:///var/run/docker.sock", "linux/amd64", ["DOCKER_DEFAULT_PLATFORM"]),
        ("arm64", "unix:///var/run/docker.sock", "linux/arm64/v8", []),
        ("amd64", "ssh://build.example.com", "linux/amd64", []),
        ("", "unix:///var/run/docker.sock", "linux/amd64", ["the arm64 server"]),
        ("", "ssh://build.example.com", "linux/amd64", []),
    ],
)
def test_emulation_problems(server, endpoint, forced, expected):
    problems = emulation_problems("arm64", server, endpoint, forced)
    assert len(problems) == len(expected)
    for problem, fragment in zip(problems, expected, strict=True):
        assert fragment in problem


@pytest.mark.parametrize(
    ("system", "machine", "answer", "expected"),
    [
        ("Darwin", "x86_64", ("1\n", ""), "arm64"),  # Rosetta on Apple Silicon
        ("Darwin", "x86_64", ("0\n", ""), "amd64"),
        ("Darwin", "x86_64", ("", "unknown oid 'hw.optional.arm64'"), "amd64"),  # Intel
        ("Darwin", "x86_64", ("", "did not answer within 10 seconds"), "amd64"),
        ("Darwin", "arm64", ("1\n", ""), "arm64"),
        ("Linux", "x86_64", ("1\n", ""), "amd64"),
    ],
)
def test_host_arch_sees_through_rosetta(system, machine, answer, expected):
    calls = []

    def run(*command):
        calls.append(command)
        return answer

    assert host_arch(system, machine, run) == expected
    assert set(calls) <= {("/usr/sbin/sysctl", "-n", "hw.optional.arm64")}


def test_healthy_setup_runs_only_read_only_commands(fake_docker, capsys):
    calls = fake_docker()
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "Client   29.8.1 (darwin/arm64)" in out
    assert "Context  desktop-linux  unix:///var/run/docker.sock" in out
    assert "Server   29.8.1 (linux/arm64) on Docker Desktop" in out
    assert "Compose  v5.1.4 (docker compose)\n" in out
    assert "none found" in out
    assert calls.read_text().splitlines() == [
        "version --format {{json .}}",
        "context inspect --format {{json .}}",
        "info --format {{json .}}",
        "system df --format {{json .}}",
        "compose version --format json",
    ]


def test_daemon_not_running(fake_docker, capsys):
    calls = fake_docker(version=DOWN)
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "Server   not reachable" in out
    assert f"! Cannot reach the Docker daemon: {NOT_RUNNING}" in out
    assert "Start Docker Desktop" in out
    assert "Disk usage" not in out
    assert "info" not in calls.read_text()
    assert "system" not in calls.read_text()


def test_disk_usage_table(fake_docker, capsys):
    fake_docker()
    assert main([]) == 0
    out = capsys.readouterr().out
    table = out.split("Disk usage\n")[1].split("\n\n")[0].splitlines()
    assert table[0].split() == ["TYPE", "TOTAL", "ACTIVE", "SIZE", "RECLAIMABLE"]
    assert table[1].split() == ["Images", "6", "2", "2.631GB", "2.498GB", "(94%)"]
    assert table[3].startswith("  Local Volumes  1      0       256.5MB")
    assert table[0].index("SIZE") == table[1].index("2.631GB")
    assert all(line == line.rstrip() for line in table)


def test_unused_images_and_build_cache_from_10_gb_are_problems(fake_docker):
    rows = [("Images", "12.5GB (88%)"), ("Local Volumes", "31GB (100%)"), ("Build Cache", "10GB")]
    df = "\n".join(json.dumps({"Type": kind, "Reclaimable": free}) for kind, free in rows)
    fake_docker(system=(df, "", 0))
    problems = diagnose("arm64")["problems"]
    assert [problem.splitlines()[0] for problem in problems] == [
        "Images: 12.5GB (88%) can be reclaimed",
        "Build Cache: 10GB can be reclaimed",
    ]
    assert problems[0].endswith("then run `docker image prune --all`")
    assert problems[1].endswith("then run `docker builder prune --all`")


def test_compose_plugin_and_standalone(fake_docker, tmp_path, capsys):
    fake_docker()
    fake_compose(tmp_path, "5.5.1")
    assert main([]) == 0
    assert "Compose  v5.1.4 (docker compose), 5.5.1 (docker-compose)" in capsys.readouterr().out


def test_missing_compose_is_not_a_problem(fake_docker, capsys):
    fake_docker(compose=NO_PLUGIN)
    assert main([]) == 0
    assert "Compose  not installed" in capsys.readouterr().out


def test_compose_v1_is_a_problem(fake_docker, tmp_path):
    fake_docker(compose=NO_PLUGIN)
    fake_compose(tmp_path, "1.29.2")
    report = diagnose("arm64")
    assert report["compose"] == {"plugin": None, "standalone": "1.29.2"}
    [problem] = report["problems"]
    assert problem.startswith("docker-compose 1.29.2 is Compose v1, which is no longer maintained")


def test_json_output(fake_docker, capsys):
    fake_docker()
    assert main(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert list(report) == [
        "machine",
        "client",
        "context",
        "server",
        "compose",
        "environment",
        "disk",
        "problems",
    ]
    assert report["server"] == {
        "version": "29.8.1",
        "platform": "linux/arm64",
        "system": "Docker Desktop",
    }
    assert report["disk"][0] == {
        "type": "Images",
        "total": "6",
        "active": "2",
        "size": "2.631GB",
        "reclaimable": "2.498GB (94%)",
    }
    assert report["problems"] == []


def test_json_output_keeps_exit_code_and_redaction(fake_docker, monkeypatch, capsys):
    url = "tcp://alice:p@ss word@build.example.com:2376"
    monkeypatch.setenv("DOCKER_HOST", url)
    fake_docker(
        version=(DOWN[0], f'parse "{url}": net/url: invalid userinfo', 1),
        context=(CONTEXT.replace("desktop-linux", "desktop-linux\\u001b[2J"), "", 0),
    )
    assert main(["--json"]) == 1
    out = capsys.readouterr().out
    for secret in ("alice", "p@ss", "ss word"):
        assert secret not in out
    assert "\x1b" not in out  # json.dumps escapes control characters
    report = json.loads(out)
    assert report["server"] is None
    assert report["context"]["name"] == "desktop-linux\x1b[2J"
    assert report["environment"] == {"DOCKER_HOST": "tcp://build.example.com:2376"}
    assert report["problems"][0].startswith(f"Cannot reach the Docker daemon: {HIDDEN}\n")


def test_failing_disk_usage_is_a_problem(fake_docker):
    fake_docker(system=("", "", 1))
    report = diagnose("arm64")
    assert report["disk"] == []
    assert report["problems"] == ["`docker system df` failed: exit status 1"]


def test_permission_denied_on_the_socket(fake_docker):
    error = (
        "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock"
    )
    fake_docker(version=(DOWN[0], error, 1))
    [problem] = diagnose("arm64")["problems"]
    assert problem.startswith(f"Cannot reach the Docker daemon: {error}\n")
    assert "docker group" in problem


def test_only_the_last_error_line_explains_the_failure(fake_docker):
    warning = "WARNING: Error loading config file: permission denied"
    fake_docker(version=(DOWN[0], f"{warning}\n{NOT_RUNNING}", 1))
    [problem] = diagnose("arm64")["problems"]
    assert problem.startswith(f"Cannot reach the Docker daemon: {NOT_RUNNING}\n")
    assert "Start Docker Desktop" in problem


def test_docker_host_is_redacted_and_blamed(fake_docker, monkeypatch, capsys):
    url = "tcp://alice:s3cret@build.example.com:2376"
    monkeypatch.setenv("DOCKER_HOST", url)
    fake_docker(
        version=(DOWN[0], f"Cannot connect to the Docker daemon at {url}", 1),
        context=(CONTEXT.replace("unix:///var/run/docker.sock", url), "", 0),
    )
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "s3cret" not in out
    assert "alice" not in out
    assert "DOCKER_HOST              tcp://build.example.com:2376" in out
    assert "DOCKER_HOST=tcp://build.example.com:2376 replaces your active context" in out


@pytest.mark.parametrize(
    ("url", "error", "reason"),
    [
        # Go's URL parser quotes the address and the part it rejects, which can be a piece of
        # the password, so a parse error is never shown when the address has credentials.
        (
            "tcp://alice:pa ss@127.0.0.1:9",
            'parse "tcp://alice:pa ss@127.0.0.1:9": net/url: invalid userinfo',
            HIDDEN,
        ),
        (
            "tcp://alice:pa/ss@127.0.0.1:9",
            'parse "tcp://alice:pa/ss@127.0.0.1:9": invalid port ":pa" after host',
            HIDDEN,
        ),
        (
            "tcp://alice:p@ss@127.0.0.1:9",
            'parse "tcp://alice:p@ss@127.0.0.1:9": net/url: invalid userinfo',
            HIDDEN,
        ),
        (
            "tcp://alice:pa/ss@127.0.0.1:9",
            'unable to parse docker host: invalid port ":pa" after host',
            HIDDEN,
        ),
        (
            "alice:s3cret@127.0.0.1:9",
            "Cannot connect to the Docker daemon at alice:s3cret@127.0.0.1:9",
            HIDDEN,
        ),
        (
            "ssh://alice@build.example.com",
            "error during connect: ssh: connect to host build.example.com port 22: refused",
            "error during connect: ssh: connect to host build.example.com port 22: refused",
        ),
    ],
)
def test_no_part_of_a_password_is_printed(fake_docker, monkeypatch, capsys, url, error, reason):
    monkeypatch.setenv("DOCKER_HOST", url)
    fake_docker(
        version=(DOWN[0], error, 1),
        context=(CONTEXT.replace("unix:///var/run/docker.sock", url), "", 0),
    )
    assert main([]) == 1
    out = capsys.readouterr().out
    for secret in ("alice", ":pa", "pa ss", "pa/ss", "p@ss", "ss@", "s3cret"):
        assert secret not in out
    assert f"! Cannot reach the Docker daemon: {reason}\n" in out


def test_credentials_in_the_context_endpoint_are_not_printed(fake_docker, capsys):
    url = "tcp://alice:pa ss@build.example.com:2376"
    fake_docker(
        version=(DOWN[0], f"Cannot connect to the Docker daemon at {url}. Is it running?", 1),
        context=(CONTEXT.replace("unix:///var/run/docker.sock", url), "", 0),
    )
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "alice" not in out
    assert "pa ss" not in out
    assert "Context  desktop-linux  tcp://build.example.com:2376\n" in out
    assert f"! Cannot reach the Docker daemon: {HIDDEN}\n" in out


def test_control_characters_from_docker_are_not_printed(fake_docker, capsys):
    server = SERVER | {"Version": "29.8.1\x1b[2J"}  # clears the screen
    info = {"OperatingSystem": "\x1b]0;owned\x07Ubuntu", "Warnings": ["WARNING: \x1b[8mhidden"]}
    fake_docker(
        version=(json.dumps({"Client": CLIENT, "Server": server}), "", 0),
        info=(json.dumps(info), "", 0),
        system=(json.dumps({"Type": "Images\x1b[8m", "Size": "1B"}), "", 0),
        compose=(json.dumps({"version": "v5.1.4\x1b[8m"}), "", 0),
    )
    assert main([]) == 1
    out = capsys.readouterr().out
    assert all(char.isprintable() or char == "\n" for char in out)
    assert "Server   29.8.1?[2J (linux/arm64) on ?]0;owned?Ubuntu\n" in out
    assert "! Daemon: ?[8mhidden" in out
    assert "\n  Images?[8m  " in out
    assert "Compose  v5.1.4?[8m (docker compose)\n" in out


def test_missing_context(fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("DOCKER_CONTEXT", "colima")
    error = (
        "Failed to initialize: unable to resolve docker endpoint:"
        ' context "colima": context not found'
    )
    fake_docker(version=("", error, 1), context=("", error, 1))
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "Client   unknown" in out
    assert "Context  unknown" in out
    assert "DOCKER_CONTEXT=colima selects the context" in out


def test_docker_host_and_context_both_set(fake_docker, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    fake_docker()
    [problem] = diagnose("arm64")["problems"]
    assert problem.startswith("DOCKER_HOST and DOCKER_CONTEXT are both set")


def test_default_platform_on_apple_silicon(fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("DOCKER_DEFAULT_PLATFORM", "linux/amd64")
    fake_docker()
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "DOCKER_DEFAULT_PLATFORM  linux/amd64" in out
    assert "! DOCKER_DEFAULT_PLATFORM=linux/amd64 makes every build and container amd64" in out


def test_daemon_warnings_are_problems(fake_docker):
    warnings = [
        "WARNING: No swap limit support",
        (
            "WARNING: API is accessible on http://0.0.0.0:2375 without encryption.\n"
            "         Access to the remote API is equivalent to root access on the host."
        ),
    ]
    fake_docker(
        info=(json.dumps({"OperatingSystem": "Ubuntu 24.04 LTS", "Warnings": warnings}), "", 0)
    )
    assert diagnose("arm64")["problems"] == [
        "Daemon: No swap limit support",
        (
            "Daemon: API is accessible on http://0.0.0.0:2375 without encryption."
            " Access to the remote API is equivalent to root access on the host."
        ),
    ]


def test_failing_docker_info_is_a_problem(fake_docker):
    fake_docker(info=("", "error during connect: EOF", 1))
    report = diagnose("arm64")
    assert report["problems"] == ["`docker info` failed: error during connect: EOF"]
    assert report["server"]["system"] is None


def test_slow_docker_times_out(fake_docker, tmp_path, monkeypatch):
    fake_docker()
    (tmp_path / "docker").write_text("#!/bin/sh\nexec /bin/sleep 5\n")
    monkeypatch.setattr(cli, "TIMEOUT", 0.2)
    [problem] = diagnose("arm64")["problems"]
    assert "`docker version` did not answer within 0.2 seconds" in problem


def test_docker_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


@pytest.mark.parametrize("entry", [".", ""])
def test_nothing_is_run_from_the_current_folder(fake_docker, tmp_path, monkeypatch, entry):
    calls = fake_docker()
    folder = tmp_path / "untrusted"
    folder.mkdir()
    for name in ["docker", "docker-compose"]:
        (folder / name).write_text(f"#!/bin/sh\necho {name} >> '{tmp_path}/planted'\n")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, str(tmp_path)]))
    assert main([]) == 0
    assert calls.exists()  # the stand-in on the absolute PATH entry answered instead
    monkeypatch.setenv("PATH", entry)
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    assert not (tmp_path / "planted").exists()


def test_absolute_path(monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "bin", "/usr/bin"]))
    assert absolute_path() == "/usr/bin"
    monkeypatch.delenv("PATH")
    assert absolute_path() == os.defpath


def test_usage_errors_exit_2():
    with pytest.raises(SystemExit) as exc:
        main(["--no-such-option"])
    assert exc.value.code == 2

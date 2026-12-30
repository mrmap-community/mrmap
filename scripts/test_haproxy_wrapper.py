#!/usr/bin/env python3
"""Offline regression suite for the HAProxy derivative image (#2348).

The monitoring reports one open CVE for each member of the busybox package set
``haproxy:3.5-alpine`` ships from its Alpine base - ``busybox``,
``busybox-binsh`` and ``ssl_client`` (#2245, #2246, #2247). The three are one
source package's installables and the latter two pin ``busybox`` at its exact
version, so they are patched together in the one derivative
``docker/docker-api/Dockerfile``, wired into ``docker-compose.yml`` as a
``build:`` + ``image:`` wrapper exactly like the postgis, pgadmin, flower and
grafana derivatives.

The daily vulnerability monitor is what makes the patch verifiable: it turns
every Compose service with both ``build:`` and ``image:`` into a
``develop-wrapper-<service>`` target and builds it from the context directory.
That contract is owned by .github/workflows/vulnerability-monitoring.yml and
tested by scripts/test_vulnerability_monitoring.py; this suite does not
re-implement it, it feeds it the real repository and asserts the decisions:

  * docker-api is a wrapper service, so its upstream pull lane is replaced by
    a scan of the patched build;
  * the context passes the workflow's path guard and really contains the
    Dockerfile the workflow builds;
  * that Dockerfile patches all three reported packages in one upgrade, runs
    the patch as root while shipping the base's unprivileged user, and carries
    the ``vuln-expires`` retirement marker;
  * the base pin, the Compose wrapper tag and the service's "Derivative of"
    comment stay one pin in three places;
  * the read-only socket proxy stays the read-only socket proxy - a wrapper
    edit must not quietly widen what this container may do;
  * no Compose overlay can silently drop the wrapper lane.

Stdlib only, like every other suite under scripts/ (see
scripts/test_release_images.py). Run from the repository root:
`python3 scripts/test_haproxy_wrapper.py`. Needs no docker and no network.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
OVERLAYS = (
    ROOT / "docker-compose.dev.yml",
    ROOT / "docker-compose.lightweight.yml",
    ROOT / "docker-compose.prebuilt.yml",
    ROOT / "docker-compose.prebuilt-frontend.yml",
)
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
DOCKERFILE = ROOT / "docker" / "docker-api" / "Dockerfile"

SERVICE = "docker-api"
CONTEXT = "./docker/docker-api"
EXPECTED_BASE = "haproxy:3.5-alpine"
WRAPPER_TAG_PREFIX = "mrmap-docker-api:"
# #2245 #2246 #2247: every reported package has to be in the upgrade, and a
# partial upgrade cannot work - the two dependants pin busybox exactly.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "ssl_client")
# What the upstream image runs as (docker-library/haproxy's `USER haproxy`).
UPSTREAM_USER = "haproxy"


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    return ok


def service_block(text: str, service: str) -> list[str] | None:
    """The raw lines of a top-level service's block, indentation-aware."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.rstrip() in (f"  {service}:", f"  {service}: {{}}"):
            start = i + 1
            break
    if start is None:
        return None
    block = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("    "):
            break  # next service key or a top-level key
        block.append(line)
    return block


def instructions(path: Path) -> list[tuple[str, str]]:
    """(keyword, text) of every real Dockerfile instruction, continuations joined."""
    parsed = []
    buffer = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not buffer and (not line or line.startswith("#")):
            continue
        buffer.append(line)
        if line.endswith("\\"):
            continue
        text = " ".join(buffer)
        buffer = []
        parsed.append((text.split(maxsplit=1)[0].upper(), text))
    return parsed


def wrapper_context_guard(workflow_text: str) -> re.Pattern:
    """The jq path guard the monitor applies to wrapper build contexts.

    Read from the workflow rather than copied, so a tightening there fails
    this suite instead of the nightly scan.
    """
    match = re.search(r"wrapper_ok:.*?test\(\"((?:[^\"\\]|\\.)*)\"\)", workflow_text, re.DOTALL)
    if match is None:
        raise AssertionError("the monitoring workflow no longer guards wrapper contexts")
    return re.compile(json.loads(f'"{match.group(1)}"'))


def main() -> int:
    passed = True
    compose = COMPOSE.read_text(encoding="utf-8")
    block = service_block(compose, SERVICE)
    if not check(f"docker-compose.yml declares a {SERVICE} service", block is not None):
        return 1
    block_text = "\n".join(block)
    body = [line.strip() for line in block if line.strip() and not line.strip().startswith("#")]

    passed &= check(
        "docker-api builds instead of pulling, so the scan covers the patched layers",
        "build:" in body and f"context: {CONTEXT}" in body,
    )
    image = next((line.split(":", 1)[1].strip() for line in body if line.startswith("image:")), "")
    passed &= check(
        "docker-api carries a first-party wrapper tag mrmap-docker-api:<version>-w<N>",
        image.startswith(WRAPPER_TAG_PREFIX)
        and re.fullmatch(r"mrmap-docker-api:[0-9][\w.]*-w\d+", image) is not None,
        image,
    )
    passed &= check(
        "the Compose service no longer pulls the upstream haproxy image",
        not any(line.startswith("image:") and "haproxy:" in line for line in body),
    )

    context = next((line.split(":", 1)[1].strip() for line in body if line.startswith("context:")), "")
    guard = wrapper_context_guard(WORKFLOW.read_text(encoding="utf-8"))
    passed &= check(
        "the build context passes the monitoring workflow's path guard",
        bool(guard.fullmatch(context)) and ".." not in context,
        context,
    )
    passed &= check(
        "the context directory holds the Dockerfile the monitor builds",
        DOCKERFILE.is_file(),
    )
    if not DOCKERFILE.is_file():
        # The monitoring plan fails closed on exactly this; so does this suite.
        print("haproxy derivative checks FAILED")
        return 1

    parsed = instructions(DOCKERFILE)
    froms = [text for keyword, text in parsed if keyword == "FROM"]
    passed &= check(
        "the derivative builds on the pinned upstream tag and names its stage",
        len(froms) == 1
        and re.fullmatch(rf"FROM {re.escape(EXPECTED_BASE)}(?:@sha256:[0-9a-f]+)? AS \S+", froms[0])
        is not None,
        "; ".join(froms),
    )

    upgrades = [text for keyword, text in parsed if keyword == "RUN" and "apk upgrade" in text]
    passed &= check(
        "one apk upgrade instruction patches the image's Alpine packages",
        len(upgrades) == 1,
        "; ".join(upgrades),
    )
    if upgrades:
        # The consolidation of #2245/#2246/#2247 in ONE change: an upgrade
        # which drops a package would close one issue and leave two open.
        missing = [pkg for pkg in PATCHED_PACKAGES
                   if not re.search(rf"\b{re.escape(pkg)}\b", upgrades[0])]
        passed &= check(
            "that one upgrade names busybox, busybox-binsh and ssl_client",
            not missing,
            f"missing {missing} from: {upgrades[0]}",
        )
        passed &= check(
            "apk upgrade refetches the repository indexes (#1958)",
            "--no-cache" in upgrades[0],
            upgrades[0],
        )
        # A whole-set upgrade would patch more than the reported class and
        # could not be pinned to it; the named trio is the accepted scope.
        passed &= check(
            "the upgrade stays scoped to the reported packages",
            re.search(r"apk upgrade\s+--no-cache\s+busybox\s+busybox-binsh\s+ssl_client\s*$",
                      upgrades[0]) is not None,
            upgrades[0],
        )

    users = [(index, text.split(maxsplit=1)[1].strip())
             for index, (keyword, text) in enumerate(parsed) if keyword == "USER"]
    apk_index = min((i for i, (keyword, text) in enumerate(parsed)
                     if keyword == "RUN" and "apk upgrade" in text), default=None)
    passed &= check(
        "apk runs as root and the image still ships the upstream unprivileged user",
        apk_index is not None
        and any(user == "root" for index, user in users if index < apk_index)
        and bool(users) and users[-1][1] == UPSTREAM_USER and users[-1][0] > apk_index,
        str(users),
    )
    passed &= check(
        "the derivative inherits upstream's runtime instead of redefining it",
        not any(keyword in ("CMD", "ENTRYPOINT", "EXPOSE", "WORKDIR", "STOPSIGNAL",
                            "HEALTHCHECK") for keyword, _ in parsed),
    )
    passed &= check(
        "the patch carries a vuln-expires retirement marker",
        any(line.strip().startswith("# vuln-expires:")
            for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()),
    )

    # One pin, three places: Renovate bumps only the Dockerfile FROM, so a
    # human moves the Compose tag and the service comment with it
    # (docs/source/development/code-quality.rst, "Derivative images of
    # third-party bases").
    from_tag = re.match(rf"FROM {re.escape(EXPECTED_BASE.split(':')[0])}:(\S+)", froms[0]) \
        if len(froms) == 1 else None
    from_version = from_tag.group(1).split("@", 1)[0] if from_tag else ""
    tag = re.fullmatch(r"mrmap-docker-api:([\w.]+)-w\d+", image)
    passed &= check(
        "the Compose wrapper tag carries the FROM's upstream version",
        bool(from_version and tag) and from_version == f"{tag.group(1)}-alpine",
        f"FROM ...:{from_version} vs image ...:{tag and tag.group(1)}",
    )
    comment = re.search(r"# Derivative of haproxy:(\S+?):", block_text)
    passed &= check(
        "the Compose 'Derivative of' comment cites the same upstream version",
        bool(from_version and comment) and comment.group(1) == from_version,
        f"comment ...:{comment and comment.group(1)} vs FROM ...:{from_version}",
    )

    # The wrapper exists to patch packages, not to change what the socket
    # proxy is allowed to do: this service is the stack's one root container
    # (scripts/system_recovery.json) reading a read-only docker.sock.
    for expectation, name in (
        ('user: "0:0"', "keeps running as the root sidecar it always was"),
        ("read_only: true", "keeps a read-only root filesystem"),
        ("cap_drop: [ALL]", "keeps every capability dropped"),
        ("security_opt: [no-new-privileges:true]", "keeps no-new-privileges"),
        ("- /var/run/docker.sock:/var/run/docker.sock:ro", "mounts the docker socket read-only"),
        ("- ./docker/docker-api/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro",
         "mounts its config read-only"),
    ):
        passed &= check(f"docker-api {name}", expectation in body, expectation)

    for overlay in OVERLAYS:
        if not overlay.is_file():
            continue
        overlay_block = service_block(overlay.read_text(encoding="utf-8"), SERVICE) or []
        passed &= check(
            f"{overlay.name} cannot drop the wrapper lane",
            not any(line.strip().startswith(("image:", "build:")) for line in overlay_block),
        )

    print("all haproxy derivative checks passed" if passed else "haproxy derivative checks FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

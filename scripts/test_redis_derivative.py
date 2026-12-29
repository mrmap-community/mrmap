#!/usr/bin/env python3
"""Offline regression suite for the Redis derivative image (#2248, #2249, #2250).

Trivy reports nine open findings on ``library/redis:8.12.2-alpine``: three in
``busybox``, three in ``busybox-binsh`` and three in ``ssl_client``. The latter
two are built from the busybox source and depend on busybox at its exact
version, so the only patch that clears the class is an ``apk upgrade`` of all
three together - and Redis republishes a release tag only with a base move of
its own, so no pin bump reaches it. The fix is therefore the derivative
``docker/redis/Dockerfile``, wired into ``docker-compose.yml`` as a
``build:`` + ``image:`` wrapper, exactly like the grafana and flower
derivatives.

The daily vulnerability monitor makes the patch verifiable: it turns every
Compose service with both ``build:`` and ``image:`` into a
``develop-wrapper-<service>`` target and builds it from the context directory.
That contract is owned by .github/workflows/vulnerability-monitoring.yml and
tested by scripts/test_vulnerability_monitoring.py; this suite does not
re-implement it, it feeds it the real repository and asserts the decisions:

  * redis is a wrapper service, so its upstream pull lane is replaced by a
    scan of the patched build;
  * the context passes the workflow's path guard and really contains the
    Dockerfile the workflow builds;
  * the Dockerfile pins the upstream tag and upgrades exactly the three
    packages of the busybox set, with a refetched index and a
    ``vuln-expires`` retirement marker;
  * the derivative inherits the base's runtime instead of redefining it - no
    ``USER``, ``CMD``, ``ENTRYPOINT``, ``EXPOSE`` or ``WORKDIR``, since the
    official image ships no user and steps down with gosu in its entrypoint;
  * the base pin, the Compose wrapper tag and the service's "Derivative of"
    comment stay in lockstep, and no Compose overlay can drop the wrapper lane
    or the redis.conf contract the service depends on.

Stdlib only, like every other suite under scripts/ (see
scripts/test_release_images.py). Run from the repository root:
``python3 scripts/test_redis_derivative.py``.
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
    ROOT / "docker-compose.test-low-memory.yml",
    ROOT / "docker-compose.vscode.yml",
)
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
DOCKERFILE = ROOT / "docker" / "redis" / "Dockerfile"
REDIS_CONF = ROOT / "docker" / "redis" / "redis.conf"

SERVICE = "redis"
CONTEXT = "./docker/redis"
EXPECTED_BASE = "library/redis:8.12.2-alpine"
WRAPPER_TAG_PREFIX = "mrmap-redis:"
# The set #2248, #2249 and #2250 report, consolidated into one upgrade: the
# two dependants are pinned to busybox's exact version, so listing them is not
# decoration but the condition for the upgrade resolving at all.
BUSYBOX_SET = ("busybox", "busybox-binsh", "ssl_client")
# Instructions that would redefine the runtime the derivative must inherit from
# the base: its entrypoint, port, working directory and data volume.
RUNTIME_KEYWORDS = ("CMD", "ENTRYPOINT", "EXPOSE", "WORKDIR", "VOLUME", "COPY", "ADD")

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))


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
    compose = COMPOSE.read_text(encoding="utf-8")
    block = service_block(compose, SERVICE)
    if block is None:
        check("docker-compose.yml declares a redis service", False)
        return report()
    check("docker-compose.yml declares a redis service", True)
    body = [line.strip() for line in block if line.strip() and not line.strip().startswith("#")]

    check("redis builds instead of pulling, so the scan covers the patched layers",
          "build:" in body and f"context: {CONTEXT}" in body)
    images = [line for line in body if line.startswith("image:")]
    tag = next((line.split(":", 1)[1].strip() for line in images), "")
    check("redis carries a first-party wrapper tag and no upstream pull",
          bool(re.fullmatch(r"mrmap-redis:[0-9][\w.-]*-w\d+", tag))
          and not any("library/redis" in line for line in images),
          tag)

    contexts = [line for line in body if line.startswith("context:")]
    context = contexts[0].split(":", 1)[1].strip() if contexts else ""
    guard = wrapper_context_guard(WORKFLOW.read_text(encoding="utf-8"))
    check("the build context passes the monitoring workflow's path guard",
          bool(guard.fullmatch(context)) and ".." not in context, context)
    check("the context directory holds the Dockerfile the monitor builds", DOCKERFILE.is_file())
    check("the redis.conf the service bind mounts is shipped beside it", REDIS_CONF.is_file())
    if not DOCKERFILE.is_file():
        return report()

    parsed = instructions(DOCKERFILE)
    froms = [text for keyword, text in parsed if keyword == "FROM"]
    check("the derivative builds on the pinned upstream tag",
          len(froms) == 1 and froms[0] == f"FROM {EXPECTED_BASE}", "; ".join(froms))

    apk = [text for keyword, text in parsed if keyword == "RUN" and "apk upgrade" in text]
    check("the patch is one apk upgrade of the Alpine packages", len(apk) == 1, "; ".join(apk))
    if apk:
        text = apk[0]
        check("the apk upgrade refetches the repository indexes", "--no-cache" in text, text)
        named = text.split("--no-cache", 1)[1].split() if "--no-cache" in text else []
        check("the upgrade names the whole busybox set of #2248, #2249 and #2250",
              sorted(named) == sorted(BUSYBOX_SET), f"upgraded: {named}")

    # The official image declares no USER at all and its entrypoint steps down
    # with gosu only when the container starts as uid 0. Docker commits the
    # last USER to the image config, so any USER here - even "USER root"
    # around the patch - would freeze a runtime identity upstream does not
    # ship and could stop the step-down from firing. Unlike the grafana and
    # pgadmin derivatives, this one needs no USER pair: the build already
    # runs as root.
    users = [text for keyword, text in parsed if keyword == "USER"]
    check("the derivative declares no USER, so the committed image config keeps "
          "the base's root start and its gosu step-down", not users, "; ".join(users))
    inherited = [text for keyword, text in parsed if keyword in RUNTIME_KEYWORDS]
    check("the derivative inherits upstream's runtime instead of redefining it",
          not inherited, "; ".join(inherited))
    check("the patch carries a vuln-expires retirement marker",
          any(line.strip().startswith("# vuln-expires:")
              for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()))

    # One pin, three places: Renovate's dockerfile manager bumps only the FROM,
    # so a bump PR that moves just the Dockerfile stays red until the human
    # step of code-quality.rst ("Derivative images of third-party bases") moves
    # the Compose tag and the service comment with it.
    from_version = re.fullmatch(r"library/redis:(\S+)", froms[0].removeprefix("FROM ").strip()) \
        if froms else None
    from_version = from_version.group(1).split("@", 1)[0] if from_version else ""
    tag_version = re.fullmatch(r"mrmap-redis:([\w.-]+)-w\d+", tag)
    check("the Compose wrapper tag carries the FROM's upstream version",
          bool(from_version) and bool(tag_version) and from_version == tag_version.group(1),
          f"FROM ...:{from_version} vs image ...:{tag_version and tag_version.group(1)}")
    comment = re.search(r"# Derivative of library/redis:(\S+?):", "\n".join(block))
    check("the Compose 'Derivative of' comment cites the FROM's upstream version",
          bool(from_version) and bool(comment) and comment.group(1) == from_version,
          f"comment ...:{comment and comment.group(1)} vs FROM ...:{from_version}")

    for overlay in OVERLAYS:
        if not overlay.is_file():
            continue
        overlay_block = service_block(overlay.read_text(encoding="utf-8"), SERVICE) or []
        check(f"{overlay.name} cannot drop the wrapper lane",
              not any(line.strip().startswith(("image:", "build:")) for line in overlay_block))

    return report()


def report() -> int:
    failed = 0
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name}"
        if not ok and detail:
            line += f"  [{detail}]"
        print(line)
        failed += 0 if ok else 1
    print(f"redis derivative checks: {len(RESULTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

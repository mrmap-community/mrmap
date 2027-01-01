#!/usr/bin/env python3
"""Offline checks for the VictoriaMetrics derivative image (#2355).

Run from the repository root: `python3 scripts/test_victoria_metrics_wrapper.py`.
Needs no docker and no network: the checks are over the committed Compose
service and the Dockerfile the daily monitoring builds as its
``develop-wrapper-victoria-metrics`` target (the contract is stated in
``.github/workflows/vulnerability-monitoring.yml`` and
``docs/source/development/code-quality.rst``).

#2355 consolidated the three findings the monitor reported on the pinned
``victoriametrics/victoria-metrics:v1.158.0`` - one open CVE each on busybox
(#2260), busybox-binsh (#2261) and ssl_client (#2262) - into ONE wrapper
change, following the grafana recipe of #2347: the subpackages busybox-binsh
and ssl_client pin busybox at its exact version, so they must be named
alongside busybox in a single ``apk upgrade`` under a ``vuln-expires``
marker, and each widened patch set bumps the Compose ``-w<N>`` suffix. Like
the flower and grafana suites, this pins the boundary the monitoring relies
on: the Compose victoria-metrics service must stay a build of
``docker/victoria-metrics/`` (a plain ``image:`` pin would silently retire
the wrapper lane and its patches), the FROM must stay in lockstep with the
Compose image tag and the service's "Derivative of" comment, and each of the
three packages must actually be named by the upgrade.

One difference the suite pins deliberately: this derivative carries no USER
instruction. The upstream release Dockerfile ships none, so the image runs
as root; a wrapper that "hardened" the runtime user would reach past the
patched CVEs and break the named data volume the deployment mounts.

Exit 0 when every check passed, 1 otherwise.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
CONTEXT = ROOT / "docker" / "victoria-metrics"
DOCKERFILE = CONTEXT / "Dockerfile"
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
OVERLAYS = (
    ROOT / "docker-compose.dev.yml",
    ROOT / "docker-compose.lightweight.yml",
    ROOT / "docker-compose.prebuilt.yml",
)

SERVICE = "victoria-metrics"
UPSTREAM = "victoriametrics/victoria-metrics"
# The consolidated patch set of #2355: the busybox family, whose children
# pin busybox at its exact version and so never move without being named.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "ssl_client")

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def service_block(text):
    """The victoria-metrics service section of a Compose file, comments included."""
    match = re.search(rf"^  {SERVICE}:\n(?:.*\n)*?(?=^\S|^  \S)", text,
                      re.MULTILINE)
    return match.group(0) if match else ""


def dockerfile_instructions(path):
    """(keyword, text) of every real instruction, continuations joined."""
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


def wrapper_context_guard(workflow_text):
    """The jq path guard the monitor applies to wrapper build contexts.

    Read from the workflow rather than copied, so a tightening there fails
    this suite instead of the nightly scan.
    """
    match = re.search(r"wrapper_ok:.*?test\(\"((?:[^\"\\]|\\.)*)\"\)",
                      workflow_text, re.DOTALL)
    if match is None:
        raise AssertionError("the monitoring workflow no longer guards wrapper contexts")
    return re.compile(json.loads(f'"{match.group(1)}"'))


def main():
    if not COMPOSE.is_file():
        print(f"FAIL  docker-compose.yml is missing  [{COMPOSE}]")
        return 1
    if not DOCKERFILE.is_file():
        # The monitoring plan fails closed on exactly this; so does this suite.
        print(f"FAIL  wrapper build context has no Dockerfile  [{DOCKERFILE}]")
        return 1

    compose = COMPOSE.read_text(encoding="utf-8")
    block = service_block(compose)
    check("the Compose victoria-metrics service still exists", bool(block))
    body = [line.strip() for line in block.splitlines()
            if line.strip() and not line.strip().startswith("#")]

    check("the Compose victoria-metrics service is a build of ./docker/victoria-metrics",
          "build:" in body and "context: ./docker/victoria-metrics" in body,
          "; ".join(body))
    image = re.search(r"^image: mrmap-victoria-metrics:(\S+)$", "\n".join(body),
                      re.MULTILINE)
    check("the Compose victoria-metrics service keeps a first-party wrapper tag",
          image is not None, "; ".join(body))
    check("the service never names the upstream image, which would retire "
          "the wrapper lane",
          not any(UPSTREAM in line for line in body))

    context = next((line.split(":", 1)[1].strip() for line in body
                    if line.startswith("context:")), "")
    guard = wrapper_context_guard(WORKFLOW.read_text(encoding="utf-8"))
    check("the build context passes the monitoring workflow's path guard",
          bool(guard.fullmatch(context)) and ".." not in context, context)

    parsed = dockerfile_instructions(DOCKERFILE)
    froms = [text for keyword, text in parsed if keyword == "FROM"]
    from_base = re.fullmatch(rf"FROM {re.escape(UPSTREAM)}:(\S+)",
                             froms[0], re.IGNORECASE) if len(froms) == 1 else None
    check("the Dockerfile is a single-FROM derivative of the upstream image",
          from_base is not None, "; ".join(froms))

    # Lockstep (code-quality.rst): the compose tag
    # mrmap-victoria-metrics:<base>-w<n> names the upstream base, and the
    # service's "Derivative of <upstream>:<version>" comment repeats it. A
    # bump that moves only one of the copies stays red until the human step
    # is taken.
    if image and from_base:
        tag_base = image.group(1).split("-w")[0]
        check("the base stays in lockstep with the Compose image tag",
              from_base.group(1) == tag_base,
              f"FROM {from_base.group(1)} vs image {image.group(1)}")
        comment = re.search(rf"# Derivative of {re.escape(UPSTREAM)}:(\S+):", block)
        check("the Compose comment names the same base as the FROM",
              comment is not None and comment.group(1) == from_base.group(1),
              block.splitlines()[0:3])

    # #2355: one upgrade instruction carries the whole consolidated set.
    upgrades = [text for keyword, text in parsed
                if keyword == "RUN" and re.search(r"\bapk\s+upgrade\b", text)]
    check("the derivative patches with exactly one apk upgrade",
          len(upgrades) == 1, "; ".join(upgrades))
    if len(upgrades) == 1:
        text = upgrades[0]
        check("the apk upgrade refetches the repository indexes",
              "--no-cache" in text, text)
        named = re.search(r"\bapk\s+upgrade\s+--no-cache\s+(.+)$", text)
        packages = named.group(1).split() if named else []
        for package in PATCHED_PACKAGES:
            check(f"{package} is apk-upgraded by the consolidated patch",
                  package in packages, text)

    # The retire-every-patch rule: without a vuln-expires marker a patched
    # package is a permanent fork of the base with no way back.
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    upgrade_lines = [i for i, line in enumerate(lines)
                     if re.match(r"^RUN\s+apk\s+upgrade\b", line)]
    check("the Dockerfile carries an apk upgrade RUN for the marker to sit on",
          bool(upgrade_lines))
    for index in upgrade_lines:
        window = "\n".join(lines[max(0, index - 12):index + 2])
        check(f"apk upgrade at line {index + 1} carries a vuln-expires marker",
              "vuln-expires" in window, lines[index])

    users = [text for keyword, text in parsed if keyword == "USER"]
    check("the derivative keeps upstream's root runtime - the upstream "
          "Dockerfile ships no USER, so a USER here would reach past the "
          "patched CVEs",
          not users, str(users))
    check("the derivative inherits upstream's runtime instead of redefining it",
          not any(keyword in ("CMD", "ENTRYPOINT", "EXPOSE", "WORKDIR")
                  for keyword, _ in parsed))

    # No overlay may silently drop the wrapper lane.
    for overlay in OVERLAYS:
        overlay_block = service_block(overlay.read_text(encoding="utf-8"))
        check(f"{overlay.name} cannot drop the wrapper lane",
              not any(line.strip().startswith(("image:", "build:"))
                      for line in overlay_block.splitlines()
                      if line.strip() and not line.strip().startswith("#")))

    failed = sum(1 for _, ok, _ in RESULTS if not ok)
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name}"
        if not ok and detail:
            line += f"  [{detail}]"
        print(line)
    print(f"{len(RESULTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

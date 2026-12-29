#!/usr/bin/env python3
"""Offline checks for the Grafana derivative image (issues #2240, #2347).

Run from the repository root: `python3 scripts/test_grafana_wrapper.py`.
Needs no docker and no network: the checks are over the committed Compose
service and the Dockerfile the daily monitoring builds as its
``develop-wrapper-grafana`` target (the contract is stated in
``.github/workflows/vulnerability-monitoring.yml`` and
``docs/source/development/code-quality.rst``).

#2347 consolidated the five Alpine packages the monitor reported on the
pinned base - the busybox family busybox, busybox-binsh and ssl_client
(#2237, #2238, #2239) and the OpenSSL libraries libcrypto3 and libssl3
(#2116, #2117) - into ONE wrapper change, following the postgis recipe of
#2037: every patched package rides a single ``apk upgrade`` under a
``vuln-expires`` marker, and widening the patch set bumps the Compose
``-w<N>`` suffix so deployments can tell the wrapper builds apart. Like the
postgis and pgadmin suites, this pins the boundary the monitoring relies on:
the Compose grafana service must stay a build of ``docker/grafana/`` (a
plain ``image:`` pin would silently retire the wrapper lane and its
patches), the FROM must stay in lockstep with the Compose image tag, and
each of the five packages must actually be named by the upgrade - the
subpackages pin busybox at its exact version, so a busybox-only line would
leave them on the vulnerable build.

Exit 0 when every check passed, 1 otherwise.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
CONTEXT = ROOT / "docker" / "grafana"
DOCKERFILE = CONTEXT / "Dockerfile"
OVERLAYS = (
    ROOT / "docker-compose.dev.yml",
    ROOT / "docker-compose.lightweight.yml",
    ROOT / "docker-compose.prebuilt.yml",
)

# The consolidated patch set of #2347.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "libcrypto3", "libssl3",
                    "ssl_client")

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def grafana_block(text):
    """The grafana service section of a Compose file, comments included."""
    match = re.search(r"^  grafana:\n(?:.*\n)*?(?=^\S|^  \S)", text,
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


def main():
    if not COMPOSE.is_file():
        print(f"FAIL  docker-compose.yml is missing  [{COMPOSE}]")
        return 1
    if not DOCKERFILE.is_file():
        # The monitoring plan fails closed on exactly this; so does this suite.
        print(f"FAIL  wrapper build context has no Dockerfile  [{DOCKERFILE}]")
        return 1

    compose = COMPOSE.read_text(encoding="utf-8")
    block = grafana_block(compose)
    check("the Compose grafana service still exists", bool(block))
    body = [line.strip() for line in block.splitlines()
            if line.strip() and not line.strip().startswith("#")]

    check("the Compose grafana service is a build of ./docker/grafana",
          "build:" in body and "context: ./docker/grafana" in body,
          "; ".join(body))
    image = re.search(r"^image: mrmap-grafana:(\S+)$", "\n".join(body),
                      re.MULTILINE)
    check("the Compose grafana service keeps a first-party wrapper tag",
          image is not None, "; ".join(body))
    check("the service never names the upstream image, which would retire "
          "the wrapper lane",
          not any("grafana/grafana" in line for line in body))

    parsed = dockerfile_instructions(DOCKERFILE)
    froms = [text for keyword, text in parsed if keyword == "FROM"]
    from_base = re.fullmatch(r"FROM grafana/grafana:(\S+)(?: AS \S+)?",
                             froms[0], re.IGNORECASE) if len(froms) == 1 else None
    check("the Dockerfile is a single-FROM derivative of grafana/grafana",
          from_base is not None, "; ".join(froms))

    # Lockstep (code-quality.rst): the compose tag
    # mrmap-grafana:<base>-w<n> names the upstream base, and the service's
    # "Derivative of <upstream>:<version>" comment repeats it. A bump that
    # moves only one of the copies stays red until the human step is taken.
    if image and from_base:
        tag_base = image.group(1).split("-w")[0]
        check("the base stays in lockstep with the Compose image tag",
              from_base.group(1) == tag_base,
              f"FROM {from_base.group(1)} vs image {image.group(1)}")
        comment = re.search(r"# Derivative of grafana/grafana:(\S+):", block)
        check("the Compose comment names the same base as the FROM",
              comment is not None and comment.group(1) == from_base.group(1),
              block.splitlines()[0:3])

    # #2347: one upgrade instruction carries the whole consolidated set.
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

    # The upgrade needs root, and the base's unprivileged runtime user must
    # survive it (the same rule the backend runtime stage pins in
    # scripts/test_release_images.py).
    users = [(i, text.split(maxsplit=1)[1].strip())
             for i, (keyword, text) in enumerate(parsed) if keyword == "USER"]
    upgrade_index = min((i for i, (keyword, text) in enumerate(parsed)
                         if keyword == "RUN" and "apk upgrade" in text),
                        default=None)
    check("the apk upgrade runs as root and the image still ships the "
          "base's unprivileged 472:472",
          upgrade_index is not None
          and any(user == "root" for i, user in users if i < upgrade_index)
          and bool(users) and users[-1][1] == "472:472"
          and users[-1][0] > upgrade_index,
          str(users))
    check("the derivative inherits upstream's runtime instead of redefining it",
          not any(keyword in ("CMD", "ENTRYPOINT", "EXPOSE", "WORKDIR")
                  for keyword, _ in parsed))

    # No overlay may silently drop the wrapper lane.
    for overlay in OVERLAYS:
        overlay_block = grafana_block(overlay.read_text(encoding="utf-8"))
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

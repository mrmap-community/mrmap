#!/usr/bin/env python3
"""Offline regression suite for the Grafana derivative image (#2240, #2241,
#2242, #2243, #2244).

``grafana/grafana:13.4.0-slim`` ships an Alpine 3.22 userland whose busybox
1.37.0-r31 and OpenSSL libraries carry the high findings Trivy reports and
which Alpine fixes in r35; Grafana republishes a release tag only with a base
move of its own, so the patch has to come from our own derivative build
(``docker/grafana/Dockerfile``) wired into ``docker-compose.yml`` as a
``build:`` + ``image:`` wrapper, exactly like the postgis derivative.

All five patched packages move in this one wrapper: ``busybox-binsh`` and
``ssl_client`` depend on busybox at its exact version and ``ssl_client``
links against ``libcrypto3`` and ``libssl3``, so upgrading busybox alone
would leave the dependants' findings open (#2241 through #2244).

The daily vulnerability monitor turns every Compose service with both
``build:`` and ``image:`` into a ``develop-wrapper-<service>`` target and
builds it from the context directory. That contract is owned by
.github/workflows/vulnerability-monitoring.yml and tested by
scripts/test_vulnerability_monitoring.py; this suite does not re-implement
it, it feeds it the real repository and asserts the decisions:

  * grafana is a wrapper service, so its upstream pull lane is replaced by a
    scan of the patched build;
  * the context passes the workflow's path guard and really contains the
    Dockerfile the workflow builds;
  * the Dockerfile pins the upstream tag and patches exactly the five
    packages the issues report, with ``apk upgrade --no-cache``, as root,
    while shipping the base's unprivileged user, and carries the
    ``vuln-expires`` retirement marker;
  * the three copies of the base version (FROM, Compose image tag, service
    comment) stay in lockstep;
  * no Compose overlay can silently drop the wrapper lane.

Stdlib only, like every other suite under scripts/ (see
scripts/test_release_images.py).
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
)
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
DOCKERFILE = ROOT / "docker" / "grafana" / "Dockerfile"

SERVICE = "grafana"
CONTEXT = "./docker/grafana"
EXPECTED_BASE = "grafana/grafana:13.4.0-slim"
WRAPPER_TAG_PREFIX = "mrmap-grafana:"
# The consolidated patch of #2240, #2241, #2242, #2243, #2244: busybox plus
# its exact-version dependants and the OpenSSL libraries ssl_client links.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "libcrypto3", "libssl3", "ssl_client")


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
    body = [line.strip() for line in block if line.strip() and not line.strip().startswith("#")]

    passed &= check(
        "grafana builds instead of pulling, so the scan covers the patched layers",
        "build:" in body and f"context: {CONTEXT}" in body,
    )
    passed &= check(
        "grafana carries a first-party wrapper tag",
        any(line.startswith("image:") and WRAPPER_TAG_PREFIX in line for line in body)
        and not any(line.startswith("image:") and "grafana/grafana" in line for line in body),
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
        return 1

    parsed = instructions(DOCKERFILE)
    froms = [text for keyword, text in parsed if keyword == "FROM"]
    passed &= check(
        "the derivative builds on the pinned upstream tag",
        len(froms) == 1
        and re.fullmatch(rf"FROM {re.escape(EXPECTED_BASE)}( AS \S+)?", froms[0]) is not None,
        "; ".join(froms),
    )
    apk = [text for keyword, text in parsed if keyword == "RUN" and "apk upgrade" in text]
    passed &= check(
        "the patch upgrades with fresh repository indexes (#1958)",
        any("--no-cache" in text for text in apk),
        "; ".join(apk),
    )
    patch = next((text for text in apk if "apk upgrade --no-cache" in text), "")
    packages = patch.split("apk upgrade --no-cache", 1)[1].split() if patch else []
    passed &= check(
        "the patch names exactly the five packages #2240 to #2244 report",
        sorted(packages) == sorted(PATCHED_PACKAGES),
        " ".join(packages),
    )

    users = [(index, text.split(maxsplit=1)[1].strip())
             for index, (keyword, text) in enumerate(parsed) if keyword == "USER"]
    apk_index = min((i for i, (keyword, text) in enumerate(parsed)
                     if keyword == "RUN" and "apk upgrade" in text), default=None)
    passed &= check(
        "apk runs as root and the image still ships the base's unprivileged user",
        apk_index is not None
        and any(user == "root" for index, user in users if index < apk_index)
        and users and users[-1][1] == "472:472" and users[-1][0] > apk_index,
        str(users),
    )
    passed &= check(
        "the patch carries a vuln-expires retirement marker",
        any(line.strip().startswith("# vuln-expires:")
            for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()),
    )
    passed &= check(
        "the derivative inherits upstream's runtime instead of redefining it",
        not any(keyword in ("CMD", "ENTRYPOINT", "EXPOSE", "WORKDIR") for keyword, _ in parsed),
    )

    # The one-pin rule for derivatives (code-quality.rst): Renovate bumps only
    # the FROM, so the Compose tag and the service comment must repeat it.
    from_version = EXPECTED_BASE.split(":", 1)[1].split("@", 1)[0]
    image_tag = next((line.split(":", 1)[1].strip() for line in body
                      if line.startswith("image:")), "")
    tag_version = re.fullmatch(r"mrmap-grafana:([\w.-]+)-w\d+", image_tag)
    passed &= check(
        "the Compose wrapper tag carries the FROM's upstream version "
        "(one PR moves the FROM, the tag and the comment together)",
        tag_version is not None and tag_version.group(1) == from_version,
        f"FROM ...:{from_version} vs image ...:{image_tag}",
    )
    comment = re.search(r"# Derivative of grafana/grafana:(\S+?):", "\n".join(block))
    passed &= check(
        "the Compose 'Derivative of' comment cites the same upstream version "
        "as the Dockerfile's FROM",
        comment is not None and comment.group(1) == from_version,
        f"comment ...:{comment.group(1) if comment else None}",
    )

    for overlay in OVERLAYS:
        overlay_block = service_block(overlay.read_text(encoding="utf-8"), SERVICE)
        merged = overlay_block or []
        passed &= check(
            f"{overlay.name} cannot drop the wrapper lane",
            not any(line.strip().startswith(("image:", "build:")) for line in merged),
        )

    print("all grafana derivative checks passed" if passed else "grafana derivative checks FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

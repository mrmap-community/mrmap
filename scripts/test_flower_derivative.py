#!/usr/bin/env python3
"""Offline regression suite for the Flower derivative image (#2251).

CVE-2026-124747 leaves every published ``mher/flower:2.2`` layer carrying
busybox 1.38.0-r9; the fix is in 1.38.0-r12 and no newer upstream tag exists
to move to, so the patch has to come from our own derivative build
(``docker/flower/Dockerfile``) wired into ``docker-compose.yml`` as a
``build:`` + ``image:`` wrapper, exactly like the postgis derivative.

The daily vulnerability monitor is what makes the patch verifiable: it turns
every Compose service with both ``build:`` and ``image:`` into a
``develop-wrapper-<service>`` target and builds it from the context directory.
That contract is owned by .github/workflows/vulnerability-monitoring.yml and
tested by scripts/test_vulnerability_monitoring.py; this suite does not
re-implement it, it feeds it the real repository and asserts the decisions:

  * flower is a wrapper service, so its upstream pull lane is replaced by a
    scan of the patched build;
  * the context passes the workflow's path guard and really contains the
    Dockerfile the workflow builds;
  * the Dockerfile pins the upstream tag, patches with ``apk upgrade``,
    runs the patch as root while shipping the upstream unprivileged user, and
    carries the ``vuln-expires`` retirement marker;
  * the patch names the packages the consolidated #2345 findings (#2252
    busybox-binsh, #2253 sqlite-libs, #2254 ssl_client) report on top of the
    busybox family, so apk resolves that family together instead of leaving
    version-pinned children behind, and keeps the blanket upgrade of #2251;
  * the Compose wrapper tag repeats the FROM's upstream version;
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
DOCKERFILE = ROOT / "docker" / "flower" / "Dockerfile"

SERVICE = "flower"
CONTEXT = "./docker/flower"
EXPECTED_BASE = "mher/flower:2.2"
WRAPPER_TAG_PREFIX = "mrmap-flower:"
# The Alpine packages the consolidated #2345 findings name, on top of the
# busybox family whose exact-version dependencies a blanket upgrade alone
# leaves behind: #2252 busybox-binsh, #2253 sqlite-libs, #2254 ssl_client.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "ssl_client", "sqlite-libs")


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
        "flower builds instead of pulling, so the scan covers the patched layers",
        "build:" in body and f"context: {CONTEXT}" in body,
    )
    passed &= check(
        "flower carries a first-party wrapper tag",
        any(line.startswith("image:") and WRAPPER_TAG_PREFIX in line for line in body)
        and not any(line.startswith("image:") and "mher/flower" in line for line in body),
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
        len(froms) == 1 and froms[0] == f"FROM {EXPECTED_BASE}",
        "; ".join(froms),
    )
    apk = [text for keyword, text in parsed if keyword == "RUN" and "apk upgrade" in text]
    passed &= check(
        "the patch upgrades the Alpine packages the tag was built with",
        any("--no-cache" in text for text in apk),
        "; ".join(apk),
    )
    # The consolidated #2345 findings survived the blanket pass of the w1
    # build: busybox-binsh and ssl_client pin busybox at its exact version and
    # sqlite-libs needs its own forced bump, so the patch has to name them.
    named = [text for text in apk
             if any(package in text.split() for package in PATCHED_PACKAGES)]
    passed &= check(
        "the patch names every package a consolidated finding reports, so apk "
        "resolves the exact-version busybox family and sqlite-libs together",
        bool(named)
        and all(package in named[0].split() for package in PATCHED_PACKAGES)
        and all("--no-cache" in segment for segment in named[0].split("&&")
                if "apk upgrade" in segment),
        "; ".join(apk),
    )
    passed &= check(
        "the named patch keeps the blanket upgrade of #2251, so no other "
        "package of the tag ships older than an upstream auto-build would",
        any(all(package not in segment.split() for package in PATCHED_PACKAGES)
            and "apk upgrade" in segment and "--no-cache" in segment
            for text in apk for segment in text.split("&&")),
        "; ".join(apk),
    )

    image_tag = next((line.split(":", 1)[1].strip() for line in body
                      if line.startswith("image:")), "")
    # One pin, three places (Dockerfile FROM, Compose tag, service comment):
    # Renovate bumps only the FROM, so the tag must repeat its version.
    base_version = froms[0].split(":", 1)[1].split("@", 1)[0] if froms else ""
    passed &= check(
        "the wrapper tag repeats the FROM's upstream version with a -w<N> "
        "build suffix (one pin, three places, as for pgadmin and postgis)",
        re.fullmatch(rf"{re.escape(WRAPPER_TAG_PREFIX)}"
                     rf"{re.escape(base_version)}-w\d+", image_tag) is not None,
        image_tag,
    )

    users = [(index, text.split(maxsplit=1)[1].strip())
             for index, (keyword, text) in enumerate(parsed) if keyword == "USER"]
    apk_index = min((i for i, (keyword, text) in enumerate(parsed)
                     if keyword == "RUN" and "apk upgrade" in text), default=None)
    passed &= check(
        "apk runs as root and the image still ships the upstream unprivileged user",
        apk_index is not None
        and any(user == "root" for index, user in users if index < apk_index)
        and users and users[-1][1] == "flower" and users[-1][0] > apk_index,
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

    for overlay in OVERLAYS:
        overlay_block = service_block(overlay.read_text(encoding="utf-8"), SERVICE)
        merged = overlay_block or []
        passed &= check(
            f"{overlay.name} cannot drop the wrapper lane",
            not any(line.strip().startswith(("image:", "build:")) for line in merged),
        )

    print("all flower derivative checks passed" if passed else "flower derivative checks FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

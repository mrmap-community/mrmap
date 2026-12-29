#!/usr/bin/env python3
"""Offline checks for the pgAdmin derivative image (#2225, #2351, #2352).

`docker/pgadmin/Dockerfile` rebuilds apk packages of the base image - krb5-libs
(#2225, #2285) and the Alpine userland of busybox, busybox-binsh, libcrypto3,
libssl3, shadow, sqlite-libs and ssl_client (#2351 consolidating #2223,
#2224, #2226, #2227, #2228 and #2229, and the earlier #2112, #2230, #2231,
#2232 and #2233) - and docker-compose.yml runs it as a wrapper service (both
`build:` and `image:`), which is what moves the service from the daily
monitoring's pull lane to its `develop-wrapper-pgadmin` build lane. This suite
pins that contract so a future edit cannot silently drop a patch, desynchronise
the two pins, ship a root-default image, or declare a wrapper whose Dockerfile
does not exist.

Run from the repository root: `python3 scripts/test_pgadmin_wrapper.py`.
Needs no network and no docker. Exit 0 when every check passed, 1 otherwise.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
DOCKERFILE = ROOT / "docker" / "pgadmin" / "Dockerfile"

# The apk packages the daily monitoring reports against dpage/pgadmin4:9.20;
# the derivative must upgrade exactly these and nothing else. Each is
# installed at a version the Alpine repository has already fixed, and within a
# group they pin each other at the exact version: busybox-binsh and ssl_client
# depend on busybox, libssl3 on libcrypto3.
PATCHED_PACKAGES = ("busybox", "busybox-binsh", "krb5-libs", "libcrypto3",
                    "libssl3", "shadow", "sqlite-libs", "ssl_client")

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def service_blocks(text):
    """{name: block} of the top-level entries of the `services:` mapping."""
    blocks, current = {}, None
    in_services = False
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks[current].append(line)
            continue
        if not line.startswith(" "):
            in_services = line.rstrip() == "services:"
            current = None
        elif in_services:
            if re.match(r"^  [A-Za-z0-9_-]+:", line):
                current = line.split(":", 1)[0].strip()
                blocks[current] = []
            elif re.match(r"^  \S", line):
                current = None  # a 2-space comment between services
            elif current:
                blocks[current].append(line)
    return {name: "\n".join(lines) for name, lines in blocks.items()}


def wrapper_services(blocks):
    """The build+image pairs, i.e. the derivatives the monitoring builds."""
    wrappers = {}
    for name, block in blocks.items():
        image = re.search(r"^    image: (\S+)", block, re.M)
        context = re.search(r"^      context: (\S+)", block, re.M)
        if image and context:
            wrappers[name] = (image.group(1), context.group(1))
    return wrappers


def test_compose_declares_pgadmin_as_a_wrapper():
    blocks = service_blocks(COMPOSE.read_text())
    check("docker-compose.yml still has a pgadmin service", "pgadmin" in blocks)
    if "pgadmin" not in blocks:
        return
    wrappers = wrapper_services(blocks)
    check("pgadmin is a wrapper: it declares build and image together",
          "pgadmin" in wrappers, repr(sorted(wrappers)))
    if "pgadmin" not in wrappers:
        return
    image, context = wrappers["pgadmin"]
    check("pgadmin builds from docker/pgadmin", context == "./docker/pgadmin",
          context)
    check("the pgadmin wrapper image is named mrmap-pgadmin:<version>-w<N>",
          re.fullmatch(r"mrmap-pgadmin:[0-9][\w.-]*-w\d+", image) is not None,
          image)


def test_dockerfile_carries_the_apk_patches():
    check("docker/pgadmin/Dockerfile exists", DOCKERFILE.is_file())
    if not DOCKERFILE.is_file():
        return
    dockerfile = DOCKERFILE.read_text()
    froms = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    check("it has exactly one FROM of a pinned dpage/pgadmin4",
          len(froms) == 1 and froms[0].startswith("dpage/pgadmin4:")
          and "latest" not in froms[0], repr(froms))
    # One RUN patches every reported package, so all six classes move together
    # and no package can be patched in a layer the monitoring does not reach.
    apks = list(re.finditer(
        r"^RUN\s+apk\s+upgrade\s+--no-cache\s+(\S[^\n]*)$", dockerfile, re.M))
    check("it patches the apk packages in exactly one apk upgrade RUN",
          len(apks) == 1, f"{len(apks)} apk upgrade RUNs")
    patched = sorted({pkg for m in apks for pkg in m.group(1).split()})
    apk = apks[0] if len(apks) == 1 else None
    expected = sorted(PATCHED_PACKAGES)
    check(f"it rebuilds exactly the reported packages {expected}",
          patched == expected, f"patched {patched}")
    if apk:
        check("the apk upgrade runs as root (the base defaults to USER 5050)",
              "USER root" in dockerfile[:apk.start()])
    # Docker commits the last USER instruction to the image config, so a
    # derivative that leaves USER root set would run pgAdmin as root: the
    # wrapper must re-drop to the base's non-root uid after the apk patch.
    users = [(m.start(), m.group(1))
             for m in re.finditer(r"^USER (\S+)$", dockerfile, re.M)]
    check("the last USER instruction is a non-root user, so the committed "
          "image config never runs pgAdmin as root",
          bool(users) and users[-1][1] not in ("root", "0"),
          repr([user for _, user in users]))
    if apk and users:
        check("privileges are dropped again after the root apk patch "
              "(the final USER is non-root and follows the apk RUN)",
              users[-1][0] > apk.start()
              and users[-1][1] not in ("root", "0"),
              f"last USER {users[-1][1]!r} at {users[-1][0]} vs apk RUN at "
              f"{apk.start()}")
    check("a vuln-expires marker promises retirement once upstream ships "
          "the fixed packages", "vuln-expires:" in dockerfile)
    if apk:
        # The retire-every-patch rule: without a marker right above the RUN the
        # patch would be a permanent fork of the base with no way back.
        lines = dockerfile.splitlines()
        run_line = dockerfile[:apk.start()].count("\n")
        window = "\n".join(lines[max(0, run_line - 12):run_line + 1])
        check("the apk upgrade carries a vuln-expires marker above it",
              "vuln-expires" in window, apk.group(0))
    # Every patched package must state why it is patched, so a later reader -
    # and the ledger issue that closes on this build - can trace it.
    comments = "\n".join(line for line in dockerfile.splitlines()
                         if line.lstrip().startswith("#"))
    for package in PATCHED_PACKAGES:
        check(f"the {package} patch is documented in the comments",
              package in comments)


def test_base_pin_and_wrapper_tag_stay_in_lockstep():
    blocks = service_blocks(COMPOSE.read_text())
    wrappers = wrapper_services(blocks)
    if "pgadmin" not in wrappers or not DOCKERFILE.is_file():
        check("the pgadmin pins are comparable", False,
              "the wrapper or its Dockerfile is missing")
        return
    from_tag = re.search(r"^FROM dpage/pgadmin4:(\S+)",
                         DOCKERFILE.read_text(), re.M)
    # A scanned @sha256 digest may be appended to the tag; the version is
    # what the two Compose copies must repeat.
    from_version = from_tag and from_tag.group(1).split("@", 1)[0]
    image_tag = re.fullmatch(r"mrmap-pgadmin:([\w.-]+)-w\d+",
                             wrappers["pgadmin"][0])
    check("the Compose wrapper tag carries the FROM's upstream version "
          "(one pin, three places: Renovate's dockerfile manager bumps only "
          "the FROM, so a human moves the Compose tag and comment with it - "
          "see code-quality.rst, 'Derivative images of third-party bases')",
          from_version and image_tag and from_version == image_tag.group(1),
          f"FROM ...:{from_version} vs image "
          f"...:{image_tag and image_tag.group(1)}")
    # The service comment is the third copy of the pin; it must not age into
    # a claim about a base this wrapper no longer builds.
    comment = re.search(r"# Derivative of dpage/pgadmin4:(\S+?):",
                        blocks["pgadmin"])
    check("the Compose 'Derivative of' comment cites the same upstream "
          "version as the Dockerfile's FROM",
          from_version and comment and comment.group(1) == from_version,
          f"comment ...:{comment and comment.group(1)} vs "
          f"FROM ...:{from_version}")


def test_every_wrapper_builds_from_an_existing_dockerfile():
    """The monitoring wrapper lane builds each context and fails closed on a
    missing Dockerfile; the same must never reach CI green."""
    wrappers = wrapper_services(service_blocks(COMPOSE.read_text()))
    check("the repository has wrapper services to check", bool(wrappers),
          repr(sorted(wrappers)))
    for name, (_, context) in sorted(wrappers.items()):
        relative = context.removeprefix("./").removeprefix("/")
        check(f"wrapper {name} has a Dockerfile in its build context",
              (ROOT / relative / "Dockerfile").is_file(), context)


def main():
    test_compose_declares_pgadmin_as_a_wrapper()
    test_dockerfile_carries_the_apk_patches()
    test_base_pin_and_wrapper_tag_stay_in_lockstep()
    test_every_wrapper_builds_from_an_existing_dockerfile()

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

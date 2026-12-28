#!/usr/bin/env python3
"""Offline checks for the pgAdmin derivative image (#2225, #2351).

`docker/pgadmin/Dockerfile` rebuilds apk packages of the base image - krb5-libs
(#2225) and the six Alpine userland packages of #2351 - and docker-compose.yml
runs it as a wrapper service (both `build:` and `image:`), which is what moves
the service from the daily monitoring's pull lane to its
`develop-wrapper-pgadmin` build lane. This suite pins that contract so a
future edit cannot silently drop a patch, desynchronise the two pins, ship a
root-default image, or declare a wrapper whose Dockerfile does not exist.

Run from the repository root: `python3 scripts/test_pgadmin_wrapper.py`.
Needs no network and no docker. Exit 0 when every check passed, 1 otherwise.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
DOCKERFILE = ROOT / "docker" / "pgadmin" / "Dockerfile"

# The base-image apk packages #2351 consolidates for this image. Each is
# installed at a version the Alpine repository has already fixed, and within a
# group they pin each other at the exact version: busybox-binsh and ssl_client
# depend on busybox, libssl3 on libcrypto3.
ALPINE_PATCH_PACKAGES = ("busybox", "busybox-binsh", "libcrypto3",
                         "libssl3", "sqlite-libs", "ssl_client")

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


def apk_upgrade_runs(dockerfile):
    """[(offset, [package, ...])] of every apk-upgrade RUN instruction."""
    runs = []
    for match in re.finditer(r"^RUN\s+apk\s+upgrade\b[^\n]*$", dockerfile, re.M):
        tokens = match.group(0).split()
        packages = [token for token in tokens[tokens.index("upgrade") + 1:]
                    if not token.startswith("--")]
        runs.append((match.start(), packages))
    return runs


def test_dockerfile_carries_the_krb5_libs_patch():
    check("docker/pgadmin/Dockerfile exists", DOCKERFILE.is_file())
    if not DOCKERFILE.is_file():
        return
    dockerfile = DOCKERFILE.read_text()
    froms = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    check("it has exactly one FROM of a pinned dpage/pgadmin4",
          len(froms) == 1 and froms[0].startswith("dpage/pgadmin4:")
          and "latest" not in froms[0], repr(froms))
    apk = re.search(r"^RUN apk upgrade --no-cache krb5-libs$", dockerfile, re.M)
    check("it rebuilds exactly the krb5-libs package", apk is not None)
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
        check("privileges are dropped again after the root krb5-libs patch "
              "(the final USER is non-root and follows the apk RUN)",
              users[-1][0] > apk.start()
              and users[-1][1] not in ("root", "0"),
              f"last USER {users[-1][1]!r} at {users[-1][0]} vs apk RUN at "
              f"{apk.start()}")
    check("a vuln-expires marker promises retirement once upstream ships "
          "the fixed package", "vuln-expires:" in dockerfile)


def test_dockerfile_patches_the_base_alpine_userland():
    """#2351: the six Alpine packages of the base are patched in this image.

    One apk transaction for all of them is part of the contract, not a style
    choice: the packages pin each other at the exact version, so a per-package
    upgrade leaves the old version of a pair installed next to the new one.
    """
    if not DOCKERFILE.is_file():
        check("docker/pgadmin/Dockerfile exists", False)
        return
    dockerfile = DOCKERFILE.read_text()
    runs = apk_upgrade_runs(dockerfile)
    patched = [packages for _, packages in runs]
    for package in ALPINE_PATCH_PACKAGES:
        check(f"{package} of the base image is apk-upgraded (#2351)",
              any(package in packages for packages in patched), repr(patched))
    check("all six move in ONE apk transaction, so no package holds the old "
          "version of its exact-version pair back",
          any(sorted(packages) == sorted(ALPINE_PATCH_PACKAGES)
              for packages in patched), repr(patched))

    # Every patch retires on its own: without a vuln-expires marker a patched
    # package is a permanent fork of the base with no way back, and every one
    # of them needs root while the committed image config must not.
    users = [(m.start(), m.group(1))
             for m in re.finditer(r"^USER (\S+)$", dockerfile, re.M)]
    for offset, packages in runs:
        label = " ".join(packages)
        window = "\n".join(dockerfile[:offset].splitlines()[-12:])
        check(f"the apk upgrade of {label} carries a vuln-expires marker",
              "vuln-expires:" in window, f"RUN apk upgrade {label}")
        check(f"the apk upgrade of {label} runs as root and before the final "
              "privilege drop",
              bool(users)
              and any(user == "root" for position, user in users
                      if position < offset)
              and users[-1][0] > offset
              and users[-1][1] not in ("root", "0"),
              repr([user for _, user in users]))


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
    test_dockerfile_carries_the_krb5_libs_patch()
    test_dockerfile_patches_the_base_alpine_userland()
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

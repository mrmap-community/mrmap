#!/usr/bin/env python3
"""Offline checks for the PostGIS derivative image (issues #1692, #2037, #2353).

Run from the repository root: `python3 scripts/test_postgis_wrapper.py`.
Needs no docker and no network: the checks are over the committed Compose
service and the Dockerfile the daily monitoring builds as its
``develop-wrapper-postgis`` target (the contract is stated in
``.github/workflows/vulnerability-monitoring.yml`` and
``docs/source/development/code-quality.rst``).

What these checks pin is the boundary the monitoring relies on: the Compose
postgis service must stay a build of ``docker/postgis/Dockerfile`` (a plain
``image:`` pin would silently retire the wrapper lane and its patches), the
base must stay in lockstep with the Compose image tag, and every patched
package must be apk-upgraded under a ``vuln-expires`` marker so the patch
retires when upstream ships the fixed package - the recipe
``scripts/vuln_triage.py`` generates for a class-C finding, of which
krb5-libs (#2037) and the nine-package set of #2353 are today's instances.

Exit 0 when every check passed, 1 otherwise.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.yml"
CONTEXT = ROOT / "docker" / "postgis"
DOCKERFILE = CONTEXT / "Dockerfile"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def postgis_block(compose):
    """The postgis service section of the Compose file, comments included."""
    match = re.search(r"^  postgis:\n(?:.*\n)*?(?=^\S|^  \S)", compose, re.MULTILINE)
    return match.group(0) if match else ""


def apk_upgrade_lines(dockerfile):
    """Line indexes of every apk-upgrade RUN in the Dockerfile."""
    return [i for i, line in enumerate(dockerfile.splitlines())
            if re.match(r"^RUN\s+apk\s+upgrade\b", line)]


def main():
    if not COMPOSE.is_file():
        print(f"FAIL  docker-compose.yml is missing  [{COMPOSE}]")
        return 1
    if not DOCKERFILE.is_file():
        # The monitoring plan fails closed on exactly this; so does this suite.
        print(f"FAIL  wrapper build context has no Dockerfile  [{DOCKERFILE}]")
        return 1

    compose = COMPOSE.read_text(encoding="utf-8")
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    block = postgis_block(compose)

    check("the Compose postgis service still exists", bool(block))
    check("the Compose postgis service is a build of ./docker/postgis",
          re.search(r"^\s+build:\n\s+context: \./docker/postgis\s*$", block,
                    re.MULTILINE) is not None)
    image = re.search(r"^\s+image: mrmap-postgis:(\S+)\s*$", block, re.MULTILINE)
    check("the Compose postgis service keeps an image tag for the build",
          image is not None, block[:200])

    # Lockstep: the compose tag mrmap-postgis:<base>-w<n> names the upstream
    # base this derivative is built from (see "Keep the base in lockstep").
    from_base = re.search(r"^FROM\s+(?:[^\s/]*/)?postgis/postgis:([^\s@]+)", dockerfile, re.MULTILINE)
    check("the Dockerfile is a derivative of postgis/postgis",
          from_base is not None)
    if image and from_base:
        # The Compose tag either already is the upstream tag (mrmap-postgis:
        # 18-3.6-alpine) or carries a wrapper suffix above it (18-3.6-w1 built
        # FROM 18-3.6-alpine), the same convention the triage suite applies.
        base_tag = re.sub(r"-w\d+$", "", image.group(1))
        expected_base = base_tag if base_tag.endswith("-alpine") else f"{base_tag}-alpine"
        check("the base stays in lockstep with the Compose image tag",
              from_base.group(1) == expected_base,
              f"FROM {from_base.group(1)} vs image {image.group(1)} "
              f"(expected base {expected_base})")

    # #2037: the base ships a krb5-libs with open HIGH findings; the fixed
    # build comes from the alpine repository until upstream re-ships it.
    check("krb5-libs is apk-upgraded in the derivative",
          re.search(r"^RUN\s+apk\s+upgrade\s+--no-cache\s+krb5-libs\s*$",
                    dockerfile, re.MULTILINE) is not None)
    check("the krb5-libs patch states the fixed version it takes",
          "1.22.4-r0" in dockerfile)

    # #2353 (merging #2039, #2041, #2042, #2043, #2255, #2256, #2257,
    # #2258, #2259): nine base packages with open CVE findings whose fixed
    # builds the alpine repository already carries. They must move in ONE
    # apk transaction: busybox-binsh and ssl_client depend on busybox at its
    # exact version, and libcrypto3 and libssl3 are one openssl build, so a
    # subset upgrade leaves a version-pinned dependency tree behind - the
    # same coupling docker/flower/Dockerfile documents for its set.
    lines = dockerfile.splitlines()
    transactions = [
        {pkg for pkg in line.split()[3:] if not pkg.startswith("-")}
        for line in lines
        if re.match(r"^RUN\s+apk\s+upgrade\s+--no-cache\s", line)
    ]
    patched_2353 = {"busybox", "busybox-binsh", "libcrypto3", "libexpat",
                    "libssl3", "libxml2", "libxslt", "sqlite-libs",
                    "ssl_client"}
    check("the nine patched packages of #2353 are apk-upgraded in one "
          "transaction",
          any(patched_2353 <= packages for packages in transactions),
          f"apk upgrade transactions: {sorted(map(sorted, transactions))}")
    busybox_set = next((packages for packages in transactions
                        if "busybox" in packages), set())
    check("busybox moves together with its exact-version dependents",
          {"busybox-binsh", "ssl_client"} <= busybox_set,
          f"transaction carrying busybox: {sorted(busybox_set)}")
    openssl_set = next((packages for packages in transactions
                        if "libcrypto3" in packages), set())
    check("libcrypto3 moves together with libssl3",
          "libssl3" in openssl_set,
          f"transaction carrying libcrypto3: {sorted(openssl_set)}")

    # The retire-every-patch rule: without a vuln-expires marker a patched
    # package is a permanent fork of the base with no way back.
    for index in apk_upgrade_lines(dockerfile):
        window = "\n".join(lines[max(0, index - 12):index + 2])
        check(f"apk upgrade at line {index + 1} carries a vuln-expires marker",
              "vuln-expires" in window, lines[index])

    # The wrapper's other class (#1692): dropping this silently re-opens 66
    # findings the gosu replacement took out.
    check("the vendored gosu is still replaced by a fixed-toolchain build",
          "gosu-builder" in dockerfile
          and re.search(r"^COPY --from=gosu-builder \S+ /usr/local/bin/gosu\s*$",
                        dockerfile, re.MULTILINE) is not None)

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

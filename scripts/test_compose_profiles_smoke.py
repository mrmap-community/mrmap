#!/usr/bin/env python3
"""Offline tests for `scripts/compose_profiles_smoke.py` (issue #1614).

Run from the repository root:  python3 scripts/test_compose_profiles_smoke.py
Needs no docker and no network for the checks of the rules themselves: every
rule is answered against a synthetic resolved configuration, so the drift the
check exists to catch is reproduced here rather than on somebody's stack. Where
docker is on PATH, the suite additionally runs the rules over the real compose
files of this checkout and prints the count it covered; without docker those
checks are skipped out loud, which is the honest smaller count rather than a
green that means nothing.

What these checks hold onto is the pair of answers the matrix must keep apart:
the full deployment waits for its log store and ships its container logs into
it, the lightweight mode starts without either and must say so in its own
configuration. Both directions of that seam fail in a way nothing notices at
runtime - a `required: false` leaking into the base file costs a deployment its
log handler on a cold start, a missing one costs a developer an `up` that
refuses to start at all.

Exit code 0 = all ran checks passed.
"""

import importlib.util
import shutil
import subprocess  # nosec B404 - probing for docker is a check of the environment
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # only the paper merge of the backup overlay needs it
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

_spec = importlib.util.spec_from_file_location(
    "compose_profiles_smoke", SCRIPTS / "compose_profiles_smoke.py")
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def config(services=None, **named):
    """A resolved-configuration document out of service definitions. Names
    carrying a dash - most of them - arrive through the dict, not as keywords."""
    merged = dict(services or {})
    merged.update(named)
    return {"services": {name: dict(body) for name, body in merged.items()}}


COREISH = {"postgis": {"image": "postgis/postgis", "restart": "unless-stopped"},
           "redis": {"image": "library/redis", "restart": "unless-stopped"},
           "docker-api": {"image": "haproxy", "restart": "unless-stopped"},
           "backend": {"image": "example/backend", "restart": "unless-stopped",
                       "depends_on": {"victoria-logs": {
                           "condition": "service_started", "required": True}}},
           "celery-worker": {"image": "example/backend", "restart": "unless-stopped"},
           "celery-beat": {"image": "example/backend", "restart": "unless-stopped"},
           "frontend": {"image": "example/frontend", "restart": "unless-stopped",
                        "logging": {"driver": "syslog", "options": {
                            "syslog-address": "udp://127.0.0.1:5514"}}},
           "victoria-logs": {"image": "example/vl", "restart": "unless-stopped"},
           "victoria-metrics": {"image": "example/vm", "restart": "unless-stopped"},
           "victoria-traces": {"image": "example/vt", "restart": "unless-stopped"},
           "grafana": {"image": "example/grafana"},
           "pgadmin": {"image": "example/pgadmin"},
           "flower": {"image": "example/flower"}}

# What the full deployment of docker-compose.yml alone runs: the one-off check
# containers belong to the development file and the backup runner of #1747 to
# docker-compose.backup.yml, so neither is in this set.
FULL_EXPECT = smoke.CORE | (smoke.TIER_SERVICES
                            - frozenset(smoke.TIERS["testing"])
                            - frozenset(smoke.OPT_IN["backup"]))


def full_like():
    """The shape of docker-compose.yml alone: no profile anywhere, the log
    store both depended on and shipped to."""
    return config(**COREISH)


def lightweight_like():
    """The shape of docker-compose.yml + docker-compose.lightweight.yml: the
    tiers profiled, the edge optional, the container logs local, the observers
    capped."""
    services = {name: dict(body) for name, body in COREISH.items()}
    services["victoria-logs"]["profiles"] = ["observability"]
    services["victoria-metrics"]["profiles"] = ["observability"]
    services["victoria-traces"]["profiles"] = ["observability"]
    services["grafana"]["profiles"] = ["observability"]
    services["pgadmin"]["profiles"] = ["admin"]
    services["flower"]["profiles"] = ["admin"]
    services["behave"] = {"image": "example/backend", "profiles": ["testing"]}
    services["backend"]["depends_on"] = {"victoria-logs": {
        "condition": "service_started", "required": False}}
    for name in ("postgis", "frontend"):
        services[name]["logging"] = {"driver": "json-file",
                                     "options": {"max-size": "10m"}}
    for name in smoke.CEILINGS:
        # as `config --no-interpolate` answers it: the default of the
        # environment variable, unparsed
        services[name]["mem_limit"] = (
            f"${{{name.upper().replace('-', '_')}_MEM_LIMIT:-"
            f"{smoke.CEILINGS[name][0]}}}")
    return config(**services)


def combination(name, files, profiles, expect):
    return {"name": name, "files": tuple(files), "profiles": tuple(profiles),
            "expect": expect}


def lite_combination(**overrides):
    """A lightweight combination over the synthetic model, with the defaults of
    a passing answer: the core tier only, the testing tier inert."""
    combo = combination("synthetic lightweight",
                        ("docker-compose.yml", "docker-compose.lightweight.yml"),
                        (), smoke.CORE)
    combo.update(overrides)
    return combo


def active_set_checks():
    lite = lightweight_like()
    running = smoke.active_services(lite)
    check("a service with no profile runs in the default mode",
          "backend" in running and "postgis" in running)
    check("a profiled service does not run without its profile",
          not any(name in running
                  for name in ("grafana", "pgadmin", "flower", "victoria-logs",
                               "victoria-metrics", "victoria-traces",
                               "behave")),
          f"got {sorted(running)}")
    check("one active profile brings exactly its own tier",
          smoke.active_services(lite, ("admin",))
          == smoke.active_services(lite) | {"pgadmin", "flower"})
    check("the observability profile brings the whole observer fleet of #1778",
          smoke.active_services(lite, ("observability",))
          == smoke.active_services(lite)
          | {"victoria-logs", "victoria-metrics", "victoria-traces", "grafana"})
    check("several profiles bring the union of their tiers",
          {"grafana", "flower", "pgadmin", "victoria-logs",
           "victoria-metrics", "victoria-traces"}.issubset(
              smoke.active_services(lite, ("admin", "observability"))))
    check("an unrelated profile activates nothing",
          smoke.active_services(lite, ("nosuch",)) == smoke.active_services(lite))


def classification_checks():
    check("every tier of the matrix is a set of distinct services",
          len(smoke.TIER_SERVICES) == sum(
              len(members) for table in (smoke.TIERS, smoke.OPT_IN)
              for members in table.values()),
          f"{smoke.TIERS} + {smoke.OPT_IN}")
    check("the core tier is exactly the services which must come back after a reboot",
          smoke.CORE == frozenset(smoke.ALWAYS_ON), f"{smoke.CORE}")
    check("both OpenTelemetry stores of #1778 sit in the observability tier",
          {"victoria-metrics", "victoria-traces"} <= set(smoke.TIERS["observability"]),
          f"{smoke.TIERS['observability']}")
    check("the testing tier holds the one-off check containers of the dev file",
          set(smoke.TIERS["testing"]) == {"pre-commit-check", "behave",
                                          "django-tests", "frontend-tests"})
    check("the full deployment documents no testing tier",
          not frozenset(smoke.TIERS["testing"])
          & next(c["expect"] for c in smoke.COMBINATIONS
                 if c["files"] == (smoke.BASE,)),
          "docker-compose.yml does not define the one-off containers")
    # #1747: the runner is only ever met by a deployment which layers the
    # overlay and names the profile; both halves gate, in the matrix as well
    # as in the compose file
    check("the full deployment documents no backup runner",
          not frozenset(smoke.OPT_IN["backup"])
          & next(c["expect"] for c in smoke.COMBINATIONS
                 if c["files"] == (smoke.BASE,)),
          "docker-compose.yml does not define the backup service")
    check("the backup overlay layered without its profile still runs no runner",
          next(c["expect"] for c in smoke.COMBINATIONS
               if c["files"] == (smoke.BASE, smoke.BACKUP)
               and not c["profiles"])
          == next(c["expect"] for c in smoke.COMBINATIONS
                  if c["files"] == (smoke.BASE,)),
          "layering the overlay must change nothing until the profile is named")
    check("the backup profile brings exactly the runner",
          next(c["expect"] for c in smoke.COMBINATIONS
               if c["files"] == (smoke.BASE, smoke.BACKUP)
               and c["profiles"] == ("backup",))
          == next(c["expect"] for c in smoke.COMBINATIONS
                  if c["files"] == (smoke.BASE,))
          | frozenset(smoke.OPT_IN["backup"]),
          "the profile must add the runner and nothing else")
    check("a service nobody classified is reported",
          smoke.unclassified(config(backend={}, jaeger={"image": "x"})) == ["jaeger"],
          f"got {smoke.unclassified(config(backend={}, jaeger={'image': 'x'}))}")
    check("the mapserver of the dev file counts as core, not as a tier",
          smoke.unclassified(config(mapserver={}, postgis={})) == [])


def dependency_checks():
    lite = lightweight_like()
    check("an optional edge into an inactive tier is not a dangling dependency",
          smoke.dangling_dependencies(lite) == [],
          f"got {smoke.dangling_dependencies(lite)}")
    broken = lightweight_like()
    broken["services"]["backend"]["depends_on"]["victoria-logs"]["required"] = True
    check("a required edge into an inactive tier is reported",
          smoke.dangling_dependencies(broken) == [("backend", "victoria-logs")],
          f"got {smoke.dangling_dependencies(broken)}")
    check("the same edge is fine once the profile runs the tier",
          smoke.dangling_dependencies(broken, ("observability",)) == [])
    short = config({"backend": {"depends_on": ["victoria-logs"]},
                    "victoria-logs": {"profiles": ["observability"]}})
    check("the short depends_on syntax is treated as required",
          smoke.dangling_dependencies(short) == [("backend", "victoria-logs")])
    check("an edge to a service which runs is never reported",
          smoke.dangling_dependencies(full_like()) == [])


def logging_checks():
    lite = lightweight_like()
    check("the lightweight mode ships no container log to an absent store",
          smoke.blind_syslog(lite) == [], f"got {smoke.blind_syslog(lite)}")
    check("the full deployment keeps shipping container logs into its store",
          smoke.blind_syslog(full_like()) == [], "the store runs there")
    regressed = lightweight_like()
    regressed["services"]["postgis"]["logging"] = {
        "driver": "syslog", "options": {"syslog-address": "udp://127.0.0.1:5514"}}
    check("a syslog driver inherited into a mode without the store is reported",
          smoke.blind_syslog(regressed) == [("postgis", "udp://127.0.0.1:5514")],
          f"got {smoke.blind_syslog(regressed)}")
    check("... and is fine again with the observability profile on",
          smoke.blind_syslog(regressed, ("observability",)) == [])
    quiet = config(postgis={"logging": {"driver": "journald"}})
    check("another driver than syslog is nobody's business",
          smoke.blind_syslog(quiet) == [])


def policy_checks():
    check("the core tier of the lightweight mode is still reboot-persistent",
          smoke.nonpersistent(lightweight_like()) == [])
    softened = lightweight_like()
    del softened["services"]["celery-worker"]["restart"]
    check("a core service which lost its restart policy is reported",
          smoke.nonpersistent(softened) == ["celery-worker"])
    check("a one-off check container is not expected to carry a restart policy",
          smoke.nonpersistent(config(behave={"image": "x"}), ()) == [])
    homeless = config({"behave": {"profiles": ["testing"]},
                       "backend": {"image": "x"}, "postgis": {"image": "x"},
                       "redis": {"image": "x"}, "docker-api": {"image": "x"},
                       "celery-worker": {"image": "x"},
                       "celery-beat": {"image": "x"},
                       "frontend": {"image": "x"}})
    check("an active service without image and build is reported",
          smoke.homeless(homeless, ("testing",)) == ["behave"])
    check("while the same service inert is not reported",
          smoke.homeless(homeless) == [])


def tiered_combination(**overrides):
    """A lightweight combination with both observer tier switched on, so every
    capped service is part of the active set."""
    combo = lite_combination(
        profiles=("observability", "admin"),
        expect=smoke.CORE | frozenset(smoke.TIERS["observability"])
        | frozenset(smoke.TIERS["admin"]))
    combo.update(overrides)
    return combo


def full_combination(**overrides):
    combo = combination("synthetic full", ("docker-compose.yml",), (),
                        FULL_EXPECT)
    combo.update(overrides)
    return combo


def ceiling_checks():
    """The memory ceilings of #1622 and #1778: the lightweight mode bounds the
    observers, the full mode bounds nothing, and a bound nobody can read is
    never a pass."""
    check("docker memory values and the un-interpolated compose default are "
          "both readable",
          smoke.memory_bytes("1g") == 1024 ** 3
          and smoke.memory_bytes("256mb") == 256 * 1024 ** 2
          and smoke.memory_bytes("1024") == 1024
          and smoke.memory_bytes("${GRAFANA_MEM_LIMIT:-1g}") == 1024 ** 3)
    check("a ceiling nobody can read is never a silent pass",
          smoke.memory_bytes("about a gig") is None
          and smoke.memory_bytes(None) is None)
    check("the lightweight mode as designed caps its observers",
          smoke.ceiling_problems(lightweight_like(), ("observability", "admin"))
          == [],
          f"got {smoke.ceiling_problems(lightweight_like(), ('observability', 'admin'))}")
    check("the lightweight mode with both observer tier on passes as designed",
          smoke.check_combination(tiered_combination(), lightweight_like())
          == [],
          f"{smoke.check_combination(tiered_combination(), lightweight_like())}")
    uncapped = lightweight_like()
    del uncapped["services"]["grafana"]["mem_limit"]
    check("an observer which lost its ceiling in the lightweight mode is "
          "reported",
          [entry[0] for entry in smoke.ceiling_problems(
              uncapped, ("observability", "admin"))] == ["grafana"],
          f"got {smoke.ceiling_problems(uncapped, ('observability', 'admin'))}")
    starved = lightweight_like()
    starved["services"]["grafana"]["mem_limit"] = "64m"
    check("a ceiling below the shipping default is reported, before it "
          "OOM-kills a healthy container",
          [entry[3] for entry in smoke.ceiling_problems(
              starved, ("observability", "admin"))] == ["out of band"],
          f"got {smoke.ceiling_problems(starved, ('observability', 'admin'))}")
    unlimited = lightweight_like()
    unlimited["services"]["pgadmin"]["mem_limit"] = "8g"
    check("a ceiling above the documented band is reported",
          [entry[3] for entry in smoke.ceiling_problems(
              unlimited, ("observability", "admin"))] == ["out of band"])
    unreadable = lightweight_like()
    unreadable["services"]["flower"]["mem_limit"] = "${FLOWER_MEM_LIMIT}"
    check("a ceiling with no readable default is reported",
          [entry[3] for entry in smoke.ceiling_problems(
              unreadable, ("observability", "admin"))] == ["unreadable"])
    check("the full deployment caps nothing - the uncapped contract of #1622",
          smoke.ceiling_problems(full_like(), capped=False) == []
          and smoke.check_combination(full_combination(), full_like()) == [])
    leaked = full_like()
    leaked["services"]["grafana"]["mem_limit"] = "1g"
    problems = smoke.check_combination(full_combination(), leaked)
    check("a ceiling leaking into the full mode fails the check",
          any("`mem_limit: 1g` in the full mode" in problem
              for problem in problems), f"{problems}")
    core_capped = lightweight_like()
    core_capped["services"]["celery-worker"]["mem_limit"] = "2g"
    full_capped = full_like()
    full_capped["services"]["backend"]["mem_limit"] = "4g"
    check("a ceiling on a service outside the tier is reported in both modes",
          smoke.stray_ceilings(core_capped, ("observability", "admin"))
          == ["celery-worker"]
          and smoke.stray_ceilings(full_capped) == ["backend"]
          and any("belongs to no tier" in problem
                  for problem in smoke.check_combination(
                      full_combination(), full_capped)))


def seam_checks():
    """check_combination's two directions of the depends_on seam, and the
    active-set assertion it makes with them."""
    ok = smoke.check_combination(
        combination("full", ("docker-compose.yml",), (), FULL_EXPECT),
        full_like())
    check("the full deployment as designed passes", ok == [], f"{ok}")
    leak = full_like()
    leak["services"]["backend"]["depends_on"]["victoria-logs"]["required"] = False
    problems = smoke.check_combination(
        combination("full", ("docker-compose.yml",), (), FULL_EXPECT),
        leak)
    check("a required: false leaking into the full mode fails the check",
          any("required" in problem for problem in problems), f"{problems}")
    forgotten = lightweight_like()
    forgotten["services"]["backend"]["depends_on"]["victoria-logs"]["required"] = True
    lite = lite_combination(expect=smoke.CORE)
    problems = smoke.check_combination(lite, forgotten)
    check("a lightweight mode which forgot required: false fails the check",
          any("required: false" in problem for problem in problems), f"{problems}")
    wrong_set = smoke.check_combination(
        lite_combination(expect=smoke.CORE | {"behave"}), lightweight_like())
    check("a combination whose documented set does not match the model fails",
          any("service(s), not the" in problem for problem in wrong_set),
          f"{wrong_set}")
    ok = smoke.check_combination(lite, lightweight_like())
    check("the lightweight default as designed passes", ok == [], f"{ok}")


def backup_overlay_seam_checks():
    """Docker-free twin of the combinations which layer
    docker-compose.backup.yml.

    The runner of #1747 lives only in that overlay, so it is the one service
    whose presence in the matrix the offline checks cannot see: without the
    docker CLI the real-files checks skip, and a runner removed from the
    overlay - or stripped of its profile, so a plain up meets it - leaves the
    offline suite green while the docker-backed matrix goes red with
    `missing: backup`. Only service names answer these combinations, and the
    YAML gives them without docker: merging the files on paper replays each
    layering combination exactly as `config` would resolve it."""
    if yaml is None:
        print("SKIP  the backup overlay seam (PyYAML not installed)")
        return
    if smoke.BACKUP not in {file for combo in smoke.COMBINATIONS
                            for file in combo["files"]}:
        print("SKIP  the backup overlay seam (no combination layers the overlay)")
        return
    docs = {}
    for file in (smoke.BASE, smoke.BACKUP):
        path = ROOT / file
        if not path.is_file():
            print(f"SKIP  the backup overlay seam ({file} is not in this checkout)")
            return
        try:
            docs[file] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as error:
            check(f"the backup overlay seam parses {file}", False, str(error))
            return
    merged = {"services": {
        **docs[smoke.BASE].get("services", {}),
        **docs[smoke.BACKUP].get("services", {})}}
    for combo in smoke.COMBINATIONS:
        if smoke.BACKUP not in combo["files"]:
            continue
        expected = combo["expect"]
        if expected == "all":
            expected = set(merged["services"])
        running = smoke.active_services(merged, combo["profiles"])
        problems = []
        if running != set(expected):
            missing = ", ".join(sorted(set(expected) - running)) or "-"
            extra = ", ".join(sorted(running - set(expected))) or "-"
            problems.append(
                f"runs {len(running)} service(s), not the {len(expected)} "
                f"the combination documents (missing: {missing}; "
                f"unexpected: {extra})")
        check(f"the real {combo['name']} agrees with the matrix on paper",
              not problems, "; ".join(problems))


def real_files_checks():
    """The rules over this checkout's real compose files, where a docker CLI
    can resolve them."""
    covered = 0
    for combo in smoke.COMBINATIONS:
        if not all((ROOT / file).is_file() for file in combo["files"]):
            print(f"SKIP  the real {combo['name']}: "
                  f"{' or '.join(f for f in combo['files'] if not (ROOT / f).is_file())} "
                  f"is not in this checkout")
            continue
        try:
            resolved = smoke.compose_config(combo["files"], combo["profiles"])
        except smoke.HarnessError as error:
            check(f"the real {combo['name']} resolves", False, str(error))
            continue
        covered += 1
        problems = smoke.check_combination(combo, resolved)
        check(f"the real {combo['name']} agrees with the matrix",
              not problems, "; ".join(problems))
    check("the docker-backed part covered every combination of the table",
          covered == len(smoke.COMBINATIONS), f"{covered} of {len(smoke.COMBINATIONS)}")


def main():
    print(f"compose_profiles_smoke tests, on {ROOT}")
    active_set_checks()
    classification_checks()
    dependency_checks()
    logging_checks()
    policy_checks()
    ceiling_checks()
    seam_checks()
    backup_overlay_seam_checks()
    if shutil.which("docker") and subprocess.run(  # nosec B603 - a fixed argv
            ["docker", "compose", "version"], capture_output=True,
            text=True).returncode == 0:
        real_files_checks()
    else:
        print("SKIP  the real compose files (no docker compose CLI on PATH)")

    width = max(len(name) for name, _, _ in RESULTS)
    failed = [(name, detail) for name, ok, detail in RESULTS if not ok]
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name:<{width}}"
        if not ok and detail:
            line += f"   <- {detail}"
        print(line)
    if failed:
        print(f"FAILED ({len(failed)} of {len(RESULTS)} checks)", file=sys.stderr)
        return 1
    print(f"OK ({len(RESULTS)} checks; skips marked above)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

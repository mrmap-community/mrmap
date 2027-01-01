#!/usr/bin/env python3
"""Offline tests for `scripts/backup_service_smoke.py` (issue #1747).

Run from the repository root:  python3 scripts/test_backup_service_smoke.py
No docker and no network: every rule is answered against a synthetic
configuration, so each failure the check exists to catch is reproduced here
rather than on somebody's stack. The real files of this checkout are then run
through the same rules, and the three checks which need the `docker` CLI are
reported as the skip they are - a smaller count read honestly beats a green
nobody measured.

What these checks hold onto is the pair of answers the add-on must keep apart:
a deployment which never asked for a backup must never meet the runner, and a
deployment which did must not be able to lose its data through the runner.
Both directions fail silently at runtime - a lost `profiles:` key costs every
deployment a container reading its volumes, a writable source mount costs a
restore its consistency, a schedule configured before #1748 costs a database
its restorable PGDATA. The #1746 record names all three. Silently too, a key
the pinned resticprofile does not have (`keep-policy`, `umask`, a renamed
failure hook) reads as a safeguard and applies nothing, and a quiesce recipe
that lost a writer service teaches the operator a hot copy - which is why the
suite drives the verified-key rules of the evidence file and the runbook rule
with the same mutation cases.

Exit code 0 = all ran checks passed.
"""

import copy
import importlib.util
import io
import contextlib
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

_spec = importlib.util.spec_from_file_location(
    "backup_service_smoke", SCRIPTS / "backup_service_smoke.py")
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

RESULTS = []

PIN = "0.34.0"
# the digest of the published 0.34.0 manifest list, as the inventory pins it
# and the evidence file records it (scripts/system_recovery.json,
# docs/source/development/evidence/backup-addon-resticprofile-1747.json)
IMAGE = ("creativeprojects/resticprofile:0.34.0@sha256:"
         "f5495831c9ebed368c4241a58752475a90cbbabd1db6c81931933881e6d231d6")
WRITERS = ["backend", "celery-beat", "celery-worker", "postgis", "redis"]
EVIDENCE = smoke.load_evidence()
INCLUDES = {"backend-media", "backend-import", "celery-state", "db-data-19",
            "mem-db-data", "grafana-data"}
MOUNT_PREFIX = smoke.SOURCE_MOUNT_PREFIX


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def operator_volumes():
    """The four operator-owned locations, as the design requires them."""
    return [
        "${MRMAP_BACKUP_CONFIG_DIR:?set it}:/etc/resticprofile:ro",
        "${MRMAP_BACKUP_CACHE_DIR:?set it}:/var/cache/resticprofile",
        "${MRMAP_BACKUP_REPO_DIR:?set it}:/repositories",
        "${MRMAP_BACKUP_PASSWORD_FILE:?set it}:/run/secrets/restic_password:ro",
    ]


def source_volumes(includes=INCLUDES):
    """The include set, read-only, under the mount prefix."""
    return [f"{volume}:{MOUNT_PREFIX}{volume}:ro" for volume in sorted(includes)]


def designed_service(**overrides):
    """The runner as #1747 specifies it: gated, pinned, idle, isolated,
    bounded, reading only what the inventory includes."""
    service = {
        "image": IMAGE,
        "profiles": ["backup"],
        "command": ["--config", "/etc/resticprofile/resticprofile.yaml",
                    "--name", "mrmap", "check"],
        "restart": "no",
        "environment": {"TZ": "${MRMAP_BACKUP_TZ:-UTC}"},
        "volumes": operator_volumes() + source_volumes(),
        "deploy": {"resources": {"limits": {"cpus": "1.0", "memory": "1g"}}},
    }
    service.update(overrides)
    return service


def designed_overlay(service=None, **top):
    overlay = {"services": {"backup": service if service is not None
                            else designed_service()}}
    overlay.update(top)
    return overlay


def designed_profile(**profile_overrides):
    """The resticprofile side as #1747 specifies it: no schedule anywhere, a
    retention policy which cannot strand the deployment, a status record, a
    failure hook, and references to credentials instead of credentials."""
    body = {
        "repository": "/repositories/mrmap",
        "password-file": "/run/secrets/restic_password",
        "cache-dir": "/var/cache/resticprofile/mrmap",
        "status-file": "/var/cache/resticprofile/status-mrmap.json",
        "tag": ["mrmap"],
        "run-after-fail": ["echo failed"],
        "retention": {"keep-daily": 14, "keep-weekly": 8, "keep-within": "30d",
                      "after-backup": True, "prune": True},
        "paths": [f"{MOUNT_PREFIX}{volume}" for volume in sorted(INCLUDES)],
    }
    body.update(profile_overrides)
    return {"global": {"version": PIN, "priority": "background"},
            "profiles": {"mrmap": body}}


def targets_of(service):
    return {mount["target"] for mount in smoke.mount_list(service)
            if mount["target"].startswith(MOUNT_PREFIX)}


def mount_case(**mutate):
    """Mount problems of the designed service with one volume list mutated:
    `mutate` names the list entry to change and its new value."""
    service = designed_service()
    volumes = service["volumes"]
    for index, value in mutate.items():
        volumes[int(index)] = value
    service["volumes"] = volumes
    return smoke.mount_problems(smoke.mount_list(service), INCLUDES)


def profile_case(**overrides):
    return smoke.profile_problems(designed_profile(**overrides), PIN,
                                  targets_of(designed_service()), EVIDENCE)


def service_case(**overrides):
    return smoke.service_problems(designed_service(**overrides), IMAGE)


def mount_parsing_checks():
    """The one piece of hand-written parsing in the check: a `${VAR:?message}`
    carries colons which are not mount separators."""
    source, target, mode = smoke.split_mount(
        "${MRMAP_BACKUP_REPO_DIR:?set MRMAP_BACKUP_REPO_DIR to a directory}:/repositories")
    check("the colons of a required-variable binding are not mount separators",
          source == "${MRMAP_BACKUP_REPO_DIR:?set MRMAP_BACKUP_REPO_DIR to a directory}"
          and target == "/repositories" and mode == "",
          f"got {source!r} {target!r} {mode!r}")
    check("a plain named volume still splits into three",
          smoke.split_mount("backend-media:/mnt/backend-media:ro")
          == ("backend-media", "/mnt/backend-media", "ro"))
    check("a volume without a mode still splits into two",
          smoke.split_mount("grafana-data:/mnt/grafana")
          == ("grafana-data", "/mnt/grafana", ""))
    check("a long-syntax mount reads its read_only flag as a mode",
          smoke.mount_list({"volumes": [
              {"type": "volume", "source": "backend-media",
               "target": "/mnt/backend-media", "read_only": True}]})
          == [{"source": "backend-media", "target": "/mnt/backend-media",
               "mode": "ro"}])


def gate_checks():
    """Opt-in is the whole point: what does not opt in must never meet the
    runner, and the base file must not know it either."""
    check("the add-on as designed violates nothing",
          smoke.overlay_problems(designed_overlay(), {"services": {"backend": {}}}) == [],
          smoke.overlay_problems(designed_overlay(), {"services": {"backend": {}}}))
    check("a second service in the overlay is reported",
          bool(smoke.overlay_problems(
              designed_overlay(services={"backup": designed_service(),
                                          "restic": {"image": "restic/restic"}}),
              {"services": {}})))
    check("a top-level volume of the overlay is reported",
          bool(smoke.overlay_problems(designed_overlay(volumes={"backup-tmp": {}}),
                                      {"services": {}})))
    check("a runner the base file already knows is reported",
          bool(smoke.overlay_problems(designed_overlay(),
                                      {"services": {"backup": {"image": "x"}}})))
    check("a runner without its profile gate is reported",
          any("profile" in problem for problem in
              service_case(profiles=None)))
    check("an unrelated profile does not gate the runner",
          any("profile" in problem for problem in service_case(profiles=["lite"])))


def pin_checks():
    """Engine and wrapper are validated as one pair, and a release tag is not
    a stable handle: the digest of the published manifest is the pin."""
    check("the pinned image of the inventory passes", service_case() == [],
          service_case())
    for image in (IMAGE.replace("f5495831", "00000000"),
                  IMAGE.split("@")[0],
                  f"resticprofile/resticprofile:{PIN}",
                  "creativeprojects/resticprofile:latest",
                  f"restic/restic:{PIN}", "creativeprojects/resticprofile"):
        check(f"image {image!r} is not the pinned image",
              any("image" in problem for problem in service_case(image=image)),
              service_case(image=image))
    check("the config-format pin of the profile is the same figure",
          any("global.version" in problem for problem in
              smoke.profile_problems(designed_profile(), "0.33.0",
                                     targets_of(designed_service()), EVIDENCE)))


def pin_consistency_checks():
    """The inventory owns the image and the evidence file vouches for it; the
    two must never drift apart, and the overlay repeats neither."""
    check("the inventory image the evidence records passes",
          smoke.pin_problems(IMAGE, EVIDENCE) == [],
          smoke.pin_problems(IMAGE, EVIDENCE))
    check("an image the evidence does not record is reported",
          bool(smoke.pin_problems("creativeprojects/resticprofile:0.33.0",
                                  EVIDENCE)))
    check("a drifted digest is reported",
          bool(smoke.pin_problems(IMAGE.replace("f5495831", "11111111"),
                                  EVIDENCE)))
    check("a pin without a digest is reported by the service rule too",
          any("digest" in problem for problem in
              smoke.service_problems(designed_service(image=IMAGE.split("@")[0]),
                                     IMAGE.split("@")[0])))


def evidence_checks():
    """The evidence file is the checker's only authority outside the files it
    checks: a missing or empty one is a harness failure, not a green run."""
    try:
        smoke.load_evidence(ROOT / "scripts" / "system_recovery.json")
    except smoke.HarnessError as error:
        check("evidence which is not the evidence file is refused",
              "carries no" in str(error) or "names no" in str(error), str(error))
    else:
        check("a file which is not the evidence file is refused", False,
              "load_evidence accepted scripts/system_recovery.json")


def runner_isolation_checks():
    """Inspecting, checking and listing a repository must work while Django
    and Redis are down - and the runner must never be able to ask the daemon."""
    check("the runner as designed is isolated", service_case() == [])
    check("a dependency on the application is reported",
          any("depends_on" in problem for problem in
              service_case(depends_on=["backend", "redis"])))
    check("even an optional dependency edge is reported",
          any("depends_on" in problem for problem in
              service_case(depends_on={"postgis": {"required": False}})))
    check("a restart policy which loops against the repository is reported",
          any("restart" in problem for problem in service_case(restart="always")))
    check("a restart policy of the always-on core is reported too",
          any("restart" in problem for problem in
              service_case(restart="unless-stopped")))
    check("joining the application network is reported",
          any("network" in problem for problem in
              service_case(networks=["mrmap-internal"])))
    check("a privileged runner is reported",
          any("privileged" in problem for problem in service_case(privileged=True)))
    check("the Docker socket is reported wherever it appears",
          any(smoke.SOCKET in problem for problem in
              mount_case(**{"3": "/var/run/docker.sock:/var/run/docker.sock:ro"})),
          mount_case(**{"3": "/var/run/docker.sock:/var/run/docker.sock:ro"}))
    check("a socket mounted on top of a named operator bind is still reported",
          any(smoke.SOCKET in problem for problem in
              smoke.mount_problems(smoke.mount_list({
                  "volumes": operator_volumes() + [
                      "backend-media:/mnt/backend-media:ro",
                      "/var/run/docker.sock:/run/secrets/restic_password"]}),
                  INCLUDES)))


def command_checks():
    """Inspection is the default; every mutation of the repository is an
    operator decision taken with `run --rm`."""
    check("the default inspection command passes", service_case() == [])
    for command in (["--name", "mrmap", "backup"],
                    ["--name", "mrmap", "check", "backup"],
                    ["--name", "mrmap", "init"],
                    ["--name", "mrmap", "forget", "--dry-run"],
                    "resticprofile run mrmap backup"):
        check(f"a default command running {command!r} is reported",
              any("command" in problem for problem in
                  service_case(command=command)),
              service_case(command=command))
    check("a command which inspects nothing is reported",
          any("command" in problem for problem in
              service_case(command=["--name", "mrmap", "snapshots"])))


def credential_checks():
    """A credential in a tracked file is no custody, and a missing one has to
    refuse the run instead of defaulting somewhere."""
    check("the runner as designed carries no credential", service_case() == [])
    for variable in ("MRMAP_BACKUP_PASSWORD", "RESTIC_PASSWORD",
                     "AWS_SECRET_ACCESS_KEY", "MRMAP_BACKUP_S3_KEY"):
        check(f"a credential-shaped environment variable {variable} is reported",
              any("environment" in problem for problem in
                  service_case(environment={"TZ": "UTC", variable: "hunter2"})),
              service_case(environment={"TZ": "UTC", variable: "hunter2"}))
    check("a timezone is not a credential",
          not any("environment" in problem for problem in
                  service_case(environment={"TZ": "${MRMAP_BACKUP_TZ:-UTC}"})))
    check("a bind which defaults instead of requiring its variable is reported",
          any("MRMAP_BACKUP_REPO_DIR" in problem and "required" in problem
              for problem in mount_case(**{
                  "2": "${MRMAP_BACKUP_REPO_DIR:-./repositories}:/repositories"})),
          mount_case(**{"2": "${MRMAP_BACKUP_REPO_DIR:-./repositories}:/repositories"}))
    check("a credential bind which lost its required marker is reported",
          any("MRMAP_BACKUP_PASSWORD_FILE" in problem
              for problem in mount_case(**{
                  "3": "${MRMAP_BACKUP_PASSWORD_FILE}:/run/secrets/restic_password:ro"})))
    check("a host path written into the overlay instead of an operator "
          "location is reported",
          any("/var/lib/mrmap-backup" in problem for problem in
              mount_case(**{"2": "/var/lib/mrmap-backup:/repositories"})),
          mount_case(**{"2": "/var/lib/mrmap-backup:/repositories"}))
    check("a repository inside the checkout is reported",
          any("operator-owned" in problem for problem in
              mount_case(**{"2": "./backup-repo:/repositories"})))
    check("an operator location nobody binds is reported",
          any("MRMAP_BACKUP_CACHE_DIR" in problem for problem in
              mount_case(**{"1": "backend-media:/mnt/extra:ro"})),
          mount_case(**{"1": "backend-media:/mnt/extra:ro"}))
    check("a bind mounted where the profile does not look is reported",
          any("/repositories" in problem for problem in
              mount_case(**{"2": "${MRMAP_BACKUP_REPO_DIR:?set it}:/repo"})))


def mount_direction_checks():
    """Read-only on everything the stack writes, writable only on the two
    locations the runner itself owns."""
    check("the include set read-only and the runner's own writes writable passes",
          mount_case() == [], mount_case())
    for index, volume in enumerate(sorted(INCLUDES)):
        writable = f"{volume}:{MOUNT_PREFIX}{volume}"
        check(f"a writable source mount of {volume} is reported",
              any(volume in problem and "writable" in problem
                  for problem in mount_case(**{str(index + 4): writable})),
              mount_case(**{str(index + 4): writable}))
    check("a writable configuration bind is reported",
          any("MRMAP_BACKUP_CONFIG_DIR" in problem
              for problem in mount_case(**{
                  "0": "${MRMAP_BACKUP_CONFIG_DIR:?set it}:/etc/resticprofile"})))
    check("a writable credential bind is reported",
          any("MRMAP_BACKUP_PASSWORD_FILE" in problem
              for problem in mount_case(**{
                  "3": "${MRMAP_BACKUP_PASSWORD_FILE:?set it}:/run/secrets/restic_password"})))
    check("a read-only repository bind is reported",
          any("MRMAP_BACKUP_REPO_DIR" in problem
              for problem in mount_case(**{
                  "2": "${MRMAP_BACKUP_REPO_DIR:?set it}:/repositories:ro"})))
    check("a read-only cache bind is reported",
          any("MRMAP_BACKUP_CACHE_DIR" in problem
              for problem in mount_case(**{
                  "1": "${MRMAP_BACKUP_CACHE_DIR:?set it}:/var/cache/resticprofile:ro"})))
    check("the target of an operator bind is fixed",
          any("MRMAP_BACKUP_CONFIG_DIR" in problem for problem in
              mount_case(**{"0": "${MRMAP_BACKUP_CONFIG_DIR:?set it}:/etc/restic:ro"})))


def include_set_checks():
    """The inventory of #1746 is the one authority for what is backed up."""
    check("the full include set passes", mount_case() == [])
    for missing in sorted(INCLUDES):
        remaining = INCLUDES - {missing}
        service = designed_service(volumes=operator_volumes()
                                   + source_volumes(remaining))
        problems = smoke.mount_problems(smoke.mount_list(service), INCLUDES)
        check(f"a source volume missing from the overlay ({missing}) is reported",
              any(missing in problem for problem in problems), problems)
    service = designed_service(volumes=operator_volumes()
                               + source_volumes(INCLUDES | {"backend-log"}))
    problems = smoke.mount_problems(smoke.mount_list(service), INCLUDES)
    check("a volume the inventory excludes is reported",
          any("backend-log" in problem for problem in problems), problems)
    service = designed_service(volumes=operator_volumes()
                               + source_volumes(INCLUDES - {"db-data-19"}))
    problems = smoke.mount_problems(smoke.mount_list(service), INCLUDES)
    check("dropping the database volume is reported, not accepted silently",
          any("db-data-19" in problem for problem in problems), problems)
    check("a stack volume mounted outside the mount prefix is reported",
          any("backend-media" in problem for problem in
              mount_case(**{"4": "backend-media:/media:ro"})),
          mount_case(**{"4": "backend-media:/media:ro"}))


def schedule_checks():
    """The rule #1746 earned: no run of a live stack before #1748 verified the
    quiesce hooks, wherever in the document a schedule would be written."""
    check("a profile without any schedule passes", profile_case() == [],
          profile_case())
    for override in (
            {"schedule": {"cron": "0 3 * * *"}},
            {"schedules": [{"cron": "0 3 * * *", "permission": "always"}]},
            {"retention": {"keep-daily": 14,
                           "schedule": {"cron": "daily"}}},
    ):
        problems = profile_case(**override)
        check(f"a configured schedule {list(override)[0]} is reported",
              any("schedul" in problem for problem in problems), problems)
    problems = profile_case()
    group = designed_profile()
    group["profiles"]["mrmap"]["schedules"] = [{"cron": "0 3 * * *"}]
    problems = smoke.profile_problems(group, PIN, targets_of(designed_service()),
                                      EVIDENCE)
    check("a schedule at the group level is reported as well",
          any("schedul" in problem for problem in problems), problems)
    check("a retention section which merely mentions a policy is no schedule",
          not any("schedul" in problem for problem in profile_case()))


def retention_checks():
    """Retention must not be able to delete the only known recoverable copy,
    and every rule it carries must be one restic v0.19.0 really has."""
    check("the retention policy as designed passes", profile_case() == [])
    check("an empty retention section is reported",
          any("retention" in problem for problem in profile_case(retention={})),
          profile_case(retention={}))
    check("a policy with no keep-* selector is reported",
          any("keep-" in problem for problem in
              profile_case(retention={"after-backup": True, "prune": True})),
          profile_case(retention={"after-backup": True, "prune": True}))
    check("the fabricated keep-policy is reported, not accepted as a guard",
          any("keep-policy" in problem for problem in
              profile_case(retention={"keep-daily": 14, "keep-policy": "last"})),
          profile_case(retention={"keep-daily": 14, "keep-policy": "last"}))
    check("a renamed keep-* rule is reported: it is no rule at all",
          any("keep-dayly" in problem for problem in
              profile_case(retention={"keep-dayly": 14})),
          profile_case(retention={"keep-dayly": 14}))
    check("forcing forget past its safeguards is reported",
          any("force" in problem for problem in
              profile_case(retention={"keep-daily": 14, "force": True})),
          profile_case(retention={"keep-daily": 14, "force": True}))
    check("the one flag which forgets everything on an empty policy is reported",
          any("unsafe-allow-remove-all" in problem for problem in
              profile_case(retention={"keep-daily": 14,
                                      "unsafe-allow-remove-all": True})),
          profile_case(retention={"keep-daily": 14,
                                  "unsafe-allow-remove-all": True}))


def distinguishability_checks():
    """A failed or partial run must never read as a healthy one."""
    check("the status record and failure hook of the design pass",
          profile_case() == [])
    check("a profile which writes no status file is reported",
          any("status-file" in problem for problem in profile_case(**{
              "status-file": None})), profile_case(**{"status-file": None}))
    check("a profile with no failure hook is reported",
          any("run-after-fail" in problem for problem in
              profile_case(**{"run-after-fail": None})),
          profile_case(**{"run-after-fail": None}))
    check("untagged snapshots are reported",
          any("tag" in problem for problem in profile_case(tag=[])),
          profile_case(tag=[]))


def verified_keys_checks():
    """The rule the review of #1747 earned: resticprofile parses an unknown key
    into nothing, so a safeguard which the pinned engine does not have reads as
    configured and never applies. The verified sets of the evidence file are
    the only thing standing between a fabricated key and a green check."""
    check("the keys of the designed profile are all verified keys",
          profile_case() == [], profile_case())
    document = designed_profile()
    document["global"]["umask"] = "0077"
    problems = smoke.profile_problems(document, PIN,
                                      targets_of(designed_service()), EVIDENCE)
    check("the fabricated global umask is reported, not trusted as a guard",
          any("umask" in problem for problem in problems), problems)
    check("a re-added keep-policy is reported wherever it appears",
          any("keep-policy" in problem for problem in
              profile_case(retention={"keep-daily": 14, "keep-policy": "last"})),
          profile_case(retention={"keep-daily": 14, "keep-policy": "last"}))
    check("a renamed failure hook is reported: its trace is never written",
          any("run-after-failed" in problem for problem in profile_case(
              **{"run-after-failed": ["echo failed"]})),
          profile_case(**{"run-after-failed": ["echo failed"]}))
    check("a PoC-style hooks list is reported",
          any("hooks" in problem for problem in profile_case(hooks=[])),
          profile_case(hooks=[]))
    check("an invented backup flag is reported, not squashed away",
          any("exclude-nonexistant" in problem for problem in profile_case(
              **{"backup": {"exclude-if-present": ".backupignore",
                            "exclude-nonexistant": True}})),
          profile_case(**{"backup": {"exclude-if-present": ".backupignore",
                                     "exclude-nonexistant": True}}))
    check("a verified backup flag passes unreported",
          not any("exclude-caches" in problem for problem in profile_case(
              **{"backup": {"exclude-if-present": ".backupignore",
                            "exclude-caches": True,
                            "tag": ["mrmap"]}})),
          profile_case(**{"backup": {"exclude-if-present": ".backupignore",
                                     "exclude-caches": True,
                                     "tag": ["mrmap"]}}))


QUIESCE_TEXT = """
Taking a backup is a quiesce decision
=====================================

.. code-block:: console

    $ docker compose stop backend celery-worker celery-beat redis flower pgadmin
    # the database last
    $ docker compose stop postgis
"""


def runbook_checks():
    """The quiesce recipe is the operator's only guide, so it is checked
    against the inventory rather than against somebody's memory of it."""
    check("the recipe as written passes",
          smoke.runbook_problems(QUIESCE_TEXT, WRITERS) == [],
          smoke.runbook_problems(QUIESCE_TEXT, WRITERS))
    text = QUIESCE_TEXT.replace(" celery-beat redis flower", " celery-beat flower")
    check("a writer the recipe never stops is reported",
          any("redis" in problem for problem in
              smoke.runbook_problems(text, WRITERS)),
          smoke.runbook_problems(text, WRITERS))
    text = QUIESCE_TEXT.replace(
        "    $ docker compose stop backend celery-worker celery-beat redis flower pgadmin\n"
        "    # the database last\n"
        "    $ docker compose stop postgis\n",
        "    $ docker compose stop postgis backend celery-worker celery-beat redis\n")
    check("a recipe which does not quiesce the database last is reported",
          any("postgis" in problem for problem in
              smoke.runbook_problems(text, WRITERS)),
          smoke.runbook_problems(text, WRITERS))
    text = QUIESCE_TEXT + "\n    keep-policy: last\n"
    check("the fabricated keep-policy is not allowed back in as prose",
          any("keep-policy" in problem for problem in
              smoke.runbook_problems(text, WRITERS)),
          smoke.runbook_problems(text, WRITERS))
    check("a page with no quiesce recipe at all is reported",
          bool(smoke.runbook_problems("no recipe here\n", WRITERS)))
    try:
        writers = smoke.load_inventory()[3]
    except smoke.HarnessError as error:
        check("the inventory names its writer services", False, str(error))
    else:
        check("the writer services this suite answers against are the "
              "inventory's", sorted(writers) == sorted(WRITERS), writers)
    try:
        text = (smoke.ROOT / smoke.RUNBOOK).read_text(encoding="utf-8")
    except OSError as error:
        check("the committed runbook is readable", False, str(error))
    else:
        problems = smoke.runbook_problems(text, WRITERS)
        check("the committed runbook covers every writer service, postgis last",
              not problems, "; ".join(problems))


def secret_checks():
    """No credential in a tracked file, at any depth, under any name - while
    the `*-file` references the design asks for stay legal."""
    check("the design's references are not secrets", profile_case() == [])
    check("a literal repository password is reported",
          any("password" in problem for problem in
              profile_case(**{"password": "hunter2"})),
          profile_case(**{"password": "hunter2"}))
    check("a credential in a nested section is reported too",
          any("credential" in problem or "secret" in problem for problem in
              profile_case(**{"s3": {"access_key_id": "AKIA",
                                     "secret_access_key": "s3cr3t"}})),
          profile_case(**{"s3": {"access_key_id": "AKIA",
                                 "secret_access_key": "s3cr3t"}}))
    check("password-file is a reference and stays legal",
          not any("password" in problem for problem in
                  profile_case(**{"password-file": "/run/secrets/restic_password"})))
    check("a credential bind elsewhere than the secret mount is reported",
          any("password-file" in problem for problem in
              profile_case(**{"password-file": "/etc/passwd"})),
          profile_case(**{"password-file": "/etc/passwd"}))
    check("a repository outside the operator's repository bind is reported",
          any("repository" in problem for problem in
              profile_case(**{"repository": "/var/cache/resticprofile/mrmap"})),
          profile_case(**{"repository": "/var/cache/resticprofile/mrmap"}))
    check("a cache sharing the repository location is reported",
          any("cache-dir" in problem for problem in
              profile_case(**{"cache-dir": "/repositories/mrmap/cache"})),
          profile_case(**{"cache-dir": "/repositories/mrmap/cache"}))


def path_consistency_checks():
    """One include set, one list: what the overlay mounts is what the profile
    reads."""
    check("mounts and paths agree in the design", profile_case() == [])
    problems = profile_case(paths=[f"{MOUNT_PREFIX}backend-media"])
    check("a mounted volume the profile never reads is reported",
          any("db-data-19" in problem for problem in problems), problems)
    problems = profile_case(paths=[f"{MOUNT_PREFIX}backend-media",
                                   f"{MOUNT_PREFIX}ghost-volume"])
    check("a path the overlay never mounts is reported",
          any("ghost-volume" in problem for problem in problems), problems)
    problems = profile_case(paths=["/etc/passwd"])
    check("a path outside the read-only mounts is reported",
          any("/etc/passwd" in problem for problem in problems), problems)
    problems = smoke.profile_problems(
        {"profiles": {"other": {"paths": [f"{MOUNT_PREFIX}backend-media"]}}},
        PIN, {f"{MOUNT_PREFIX}backend-media"}, EVIDENCE)
    check("a profile the overlay's command does not name is reported",
          any("mrmap" in problem for problem in problems), problems)


def tracked_file_checks():
    """The operator directory of the repository may hold the profile and its
    documentation, and nothing that looks like a credential."""
    with tempfile.TemporaryDirectory() as workdir:
        directory = Path(workdir)
        clean = directory / "clean"
        clean.mkdir()
        (clean / "resticprofile.yaml").write_text("global: {}\n")
        (clean / "README.md").write_text("notes\n")
        check("the operator directory as populated passes",
              smoke.tracked_secret_problems(clean) == [],
              smoke.tracked_secret_problems(clean))
        (clean / "restic_password").write_text("hunter2\n")
        check("a password file beside the profile is reported",
              any("restic_password" in problem for problem in
                  smoke.tracked_secret_problems(clean)),
              smoke.tracked_secret_problems(clean))
        (clean / "restic_password").unlink()
        (clean / "id_ed25519.key").write_text("private\n")
        check("a key file in the tracked directory is reported",
              any("id_ed25519.key" in problem for problem in
                  smoke.tracked_secret_problems(clean)),
              smoke.tracked_secret_problems(clean))
        (clean / "id_ed25519.key").unlink()
        (clean / "repository.tar").write_text("binary\n")
        check("a stray archive in the tracked directory is reported",
              any("repository.tar" in problem for problem in
                  smoke.tracked_secret_problems(clean)),
              smoke.tracked_secret_problems(clean))
        check("a missing operator directory is reported",
              bool(smoke.tracked_secret_problems(directory / "absent")))


def real_files_checks():
    """The same rules over this checkout, and the honest report of what could
    not be asked without docker."""
    if smoke.yaml is None:
        # Every rule above answers over plain dictionaries; only the three
        # documents of this checkout need PyYAML, so their absence is
        # reported as the skip it is, the way the sibling suites of
        # check_repo_tooling.sh handle a missing host dependency.
        print("SKIP  the three documents of the add-on are not read here "
              "(PyYAML is not installed for this interpreter)")
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed):
            code = smoke.main()
        check("without PyYAML the check refuses to answer and exits 2",
              code == 2 and "PyYAML" in printed.getvalue(), printed.getvalue())
        return
    try:
        pinned, pinned_image, included, writers = smoke.load_inventory()
        evidence = smoke.load_evidence()
        base = smoke.load_yaml(smoke.ROOT / smoke.BASE)
        overlay = smoke.load_yaml(smoke.ROOT / smoke.OVERLAY)
        profile = smoke.load_yaml(smoke.ROOT / smoke.PROFILE)
        runbook = (smoke.ROOT / smoke.RUNBOOK).read_text(encoding="utf-8")
    except (smoke.HarnessError, OSError) as error:
        check("the documents of the add-on are readable", False, str(error))
        return
    service = (overlay.get("services") or {}).get("backup")
    problems = smoke.overlay_problems(overlay, base)
    problems += smoke.pin_problems(pinned_image, evidence)
    problems += smoke.runbook_problems(runbook, writers)
    mounts = smoke.mount_list(service) if service else []
    if service:
        problems += smoke.service_problems(service, pinned_image)
        problems += smoke.mount_problems(mounts, included)
        problems += smoke.profile_problems(
            profile, pinned, targets_of(service), evidence)
    problems += smoke.tracked_secret_problems()
    check("the committed add-on violates none of the rules", not problems,
          "; ".join(problems))
    check("the inventory include set is the real one of #1746",
          included == INCLUDES, f"{sorted(included)}")
    check("the committed overlay gates its runner and adds nothing else",
          service and service.get("profiles") == ["backup"]
          and set(overlay["services"]) == {"backup"})
    check("the committed documents carry no schedule at all",
          not [key for key, _ in smoke.walk_keys(overlay)
               if smoke.SCHEDULE_KEY.search(key)]
          and not [key for key, _ in smoke.walk_keys(profile)
                   if smoke.SCHEDULE_KEY.search(key)])

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = smoke.main()
    printed = output.getvalue()
    check("running the check over this checkout answers 0", code == 0, printed)
    if smoke.docker_available():
        check("a docker host is asked every question including the probes",
              "SKIPPED" not in printed, printed)
    else:
        check("without docker the three CLI checks are skipped out loud",
              "SKIPPED" in printed and "docker" in printed
              and all(label in printed for label in
                      ("credential bindings", "stack resolution",
                       "container probes")),
              printed)


mount_parsing_checks()
gate_checks()
pin_checks()
pin_consistency_checks()
evidence_checks()
runner_isolation_checks()
command_checks()
credential_checks()
mount_direction_checks()
include_set_checks()
schedule_checks()
retention_checks()
verified_keys_checks()
distinguishability_checks()
runbook_checks()
secret_checks()
path_consistency_checks()
tracked_file_checks()
real_files_checks()

failures = 0
for name, ok, detail in RESULTS:
    if ok:
        print(f"PASS  {name}")
    else:
        failures += 1
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))
print(f"{'OK' if not failures else 'FAILED'} "
      f"({len(RESULTS) - failures} of {len(RESULTS)} checks passed)")
raise SystemExit(1 if failures else 0)

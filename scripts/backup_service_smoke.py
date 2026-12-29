#!/usr/bin/env python3
"""backup_service_smoke: does the opt-in backup add-on of #1747 still keep its promises?

Run from the repository root:  python3 scripts/backup_service_smoke.py
Exit 0 when the add-on is as designed, 1 when one of its promises is broken, 2
when the harness itself could not answer (a file of the trio is missing, the
YAML does not parse, PyYAML is not installed). The three checks which need the
`docker` CLI report themselves as skipped on a host without it, so the printed
count is the honest smaller one rather than a green nobody measured.

Why these rules exist, and nowhere else
---------------------------------------
`docker-compose.backup.yml` hands a container read access to every durable
volume of the stack and write access to an encrypted repository. Everything
that makes that safe is a property of the configuration, and nothing but this
check enforces it: a writable source mount, a `depends_on` which drags Django
up with a `run`, a `mem_limit` which starves the serving stack, a schedule
added before #1748 verified the quiesce hooks, or a repository password that
ended up in a tracked file all stay completely invisible until somebody
restores from the result. The #1746 record
(docs/source/development/system-recovery-poc.rst) is the reason for the harder
rules: a live copy of PGDATA restored corrupted, so the schedule stays off and
the include set stays exactly the inventory's; and a credential kept where the
data is kept is no custody at all, so the password arrives as a 0600 file the
overlay only ever references.

What is checked follows from that record and the issue's acceptance criteria:

  * the service is the only one the overlay adds, and the Compose profile gate
    is what makes it opt-in - the base file must not know it;
  * the image is the digest-pinned official resticprofile image, read from
    scripts/system_recovery.json and cross-checked against the evidence file,
    never repeated here - release tags are rebuilt when the bundled restic
    moves, so only the content digest is a stable handle;
  * the runner inspects without the application: no `depends_on`, no Docker
    socket, no application network, a command which is an inspection and never
    a backup or an `init`;
  * every stack volume of the include set is mounted read-only, and only the
    include set - cross-checked against the inventory, the one authority;
  * configuration, cache and repository are three separate operator-owned
    locations outside the checkout, each a required `${VAR:?}` binding, so a
    missing one refuses the run instead of quietly writing into the project;
  * no secret value is tracked anywhere: no credential-shaped option, no
    credential-shaped environment variable, no credential-looking file beside
    the profile;
  * every profile key is one the pinned engines really parse: the verified
    sets of
    docs/source/development/evidence/backup-addon-resticprofile-1747.json.
    resticprofile swallows unknown keys (mapstructure keeps the remainder)
    and strips unknown restic flags silently, so a fabricated safeguard -
    historically a `keep-policy` and a global `umask` - reads as configured
    here and is a no-op at runtime; the evidence-backed key check is the only
    gate;
  * retention cannot delete the only known recoverable copy: it carries a
    non-empty keep-* set, which is restic's own guard (forget refuses an
    empty policy and keeps the oldest snapshot of a group), and a failed run
    stays distinguishable (status file plus a failure hook), which is what
    the runbook's freshness alert reads;
  * the runbook's quiesce recipe stops every writer service the inventory
    names, postgis last - the recipe is the operator's only guide and a hot
    copy of PGDATA was measured restoring corrupted;
  * no schedule is configured anywhere until #1748 says otherwise.

The rules are functions over parsed documents, so
scripts/test_backup_service_smoke.py can reproduce every failure offline
against a synthetic configuration instead of waiting for somebody's stack to
drift.
"""

import json
import os
import re
import shutil
import subprocess  # nosec B404 - asking docker a question is the point of three checks
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - host preparation
    # The rule functions answer over plain dictionaries, so only the checks
    # which read the three documents need PyYAML; load_yaml says so when asked.
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
BASE = "docker-compose.yml"
OVERLAY = "docker-compose.backup.yml"
PROFILE = "docker/backup/resticprofile.yaml"
INVENTORY = "scripts/system_recovery.json"
EVIDENCE = "docs/source/development/evidence/backup-addon-resticprofile-1747.json"
RUNBOOK = "docs/source/administration/backup-operator-runbook.rst"

SERVICE = "backup"
GATE = "backup"
PROFILE_NAME = "mrmap"

# The four locations the operator owns. `:?` makes each of them required, which
# is what turns a missing credential into a refused run; the mode is part of the
# contract - the runner reads configuration and credential, writes cache and
# repository, and nothing else.
CONFIG_VARIABLE = "MRMAP_BACKUP_CONFIG_DIR"
CACHE_VARIABLE = "MRMAP_BACKUP_CACHE_DIR"
REPO_VARIABLE = "MRMAP_BACKUP_REPO_DIR"
PASSWORD_VARIABLE = "MRMAP_BACKUP_PASSWORD_FILE"
OPERATOR_BINDS = {
    CONFIG_VARIABLE: ("/etc/resticprofile", True),
    CACHE_VARIABLE: ("/var/cache/resticprofile", False),
    REPO_VARIABLE: ("/repositories", False),
    PASSWORD_VARIABLE: ("/run/secrets/restic_password", True),
}
PASSWORD_TARGET = OPERATOR_BINDS[PASSWORD_VARIABLE][0]
SOURCE_MOUNT_PREFIX = "/mnt/"
SOCKET = "/var/run/docker.sock"

# resticprofile keys which would schedule a run: #1748 has to verify the
# lifecycle hooks before a scheduled backup of a live stack may exist at all
SCHEDULE_KEY = re.compile(r"schedul|cron", re.IGNORECASE)
# a key naming a credential means the credential itself sits in a tracked file;
# the `*-file` forms are references, which is what the design asks for
SECRET_KEY = re.compile(r"password|secret|token|credential|api[-_]?key", re.IGNORECASE)
FILE_KEY = re.compile(r"[-_]file$", re.IGNORECASE)
SECRET_ENV = re.compile(r"PASS|SECRET|TOKEN|CREDENTIAL|_KEY\b", re.IGNORECASE)
CREDENTIAL_FILE = re.compile(r"password|secret|credential|\.key$", re.IGNORECASE)
DOCUMENT_SUFFIXES = (".yaml", ".yml", ".md", ".rst", ".example", ".txt")
# verbs which change the repository: an operator decision made with `run`,
# never something activating a profile does
MUTATING_COMMAND = ("backup", "init", "forget", "prune", "restore")
# a quiesce recipe line: `$ docker compose ... stop svc svc ...`
STOP_LINE = re.compile(r"docker compose\b.*\bstop\s+([a-z][a-z0-9 -]*)")
# the fabricated safeguard in its configured form; prose which names the key
# only to deny it (``keep-policy`` does not exist) stays readable
KEEP_POLICY_CLAIM = re.compile(r"keep-policy\s*:")


def shown(path):
    """A repository-relative path when there is one, so a reported file is
    findable; a synthetic one of the test suite is shown as it was given."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


class HarnessError(Exception):
    """The check could not be run at all - a missing file, a document which is
    not YAML. Kept apart from a violated promise, which is a real answer."""


def load_yaml(path):
    if yaml is None:
        raise HarnessError(
            f"{shown(path)} cannot be read: PyYAML is not installed for this "
            "interpreter, so the compose and profile documents cannot be "
            "read; install it (the repository tooling suites need it)")
    if not path.is_file():
        raise HarnessError(f"{shown(path)} is missing")
    try:
        document = yaml.safe_load(path.read_text())
    except yaml.YAMLError as error:
        raise HarnessError(f"{shown(path)} is not readable YAML: {error}")
    if not isinstance(document, dict):
        raise HarnessError(f"{shown(path)} holds no mapping")
    return document


def load_inventory(path=ROOT / INVENTORY):
    """The one authority for the pin, the include set and the writer services
    (#1746), so the overlay never carries a second copy of any of them."""
    if not path.is_file():
        raise HarnessError(f"{shown(path)} is missing")
    inventory = json.loads(path.read_text())
    included = {row["id"] for row in inventory["inventory"]
                if row.get("decision") == "include"
                and row.get("kind") == "named-volume"}
    resticprofile = inventory["tools"]["resticprofile"]
    return (resticprofile["pinned_version"], resticprofile["pinned_image"],
            included, list(inventory["policy"]["writer_services"]))


def load_evidence(path=ROOT / EVIDENCE):
    """The externally verified key sets and digests of the engines - the
    authority the offline rules answer against, so a claim about resticprofile
    is never answered by the profile itself."""
    if not path.is_file():
        raise HarnessError(f"{shown(path)} is missing")
    try:
        evidence = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise HarnessError(f"{shown(path)} is not readable JSON: {error}")
    for key in ("verified_global_keys", "verified_profile_keys",
                "verified_retention_keys"):
        if not isinstance(evidence.get(key), list) or not evidence[key]:
            raise HarnessError(f"{shown(path)} carries no {key}")
    if not (evidence.get("image") or {}).get("pinned_image"):
        raise HarnessError(f"{shown(path)} names no pinned image")
    return evidence


def split_mount(mount):
    """(source, target, mode) of one Compose short-syntax volume, with the
    colons of a `${VAR:?message}` kept out of the split."""
    separators, depth = [], 0
    for index, char in enumerate(mount):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == ":" and depth == 0:
            separators.append(index)
    if not separators:
        return mount, "", ""
    first, last = separators[0], separators[-1]
    if len(separators) == 1:
        return mount[:first], mount[first + 1:], ""
    return mount[:first], mount[first + 1:last], mount[last + 1:]


def walk_keys(node):
    """Every mapping key of a document, however deeply nested, with its value -
    the shape the schedule and secret rules ask about."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key), value
            yield from walk_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk_keys(item)


def mount_list(service):
    """The service's volumes as parsed mounts, tolerating the long syntax."""
    mounts = []
    for entry in service.get("volumes") or []:
        if isinstance(entry, str):
            source, target, mode = split_mount(entry)
            mounts.append({"source": source, "target": target, "mode": mode})
        elif isinstance(entry, dict):
            mounts.append({"source": str(entry.get("source") or ""),
                           "target": str(entry.get("target") or ""),
                           "mode": "ro" if entry.get("read_only") else ""})
    return mounts


def overlay_problems(overlay, base):
    """What the overlay file as a whole must and must not say."""
    problems = []
    own = sorted(set(overlay) - {"services"})
    if own:
        problems.append(
            f"the overlay declares top-level {', '.join(own)}: it owns no state "
            f"and no network of its own, every named volume and network it "
            f"uses belongs to {BASE}")
    services = overlay.get("services") or {}
    if set(services) != {SERVICE}:
        problems.append(
            f"the overlay defines {sorted(services)}; exactly one service, "
            f"{SERVICE}, is what makes the add-on opt-in")
        return problems
    if SERVICE in (base.get("services") or {}):
        problems.append(
            f"{BASE} defines a {SERVICE} service: the add-on would run in "
            f"every deployment and stop being opt-in")
    return problems


def service_problems(service, pinned_image):
    """The runner's own contract: pinned, gated, idle, isolated, bounded."""
    problems = []
    if GATE not in (service.get("profiles") or []):
        problems.append(
            f"the {SERVICE} service carries no `{GATE}` profile; a plain "
            f"`up` of the stack would start the backup runner")
    image = str(service.get("image") or "")
    if image != pinned_image:
        problems.append(
            f"image is {image!r}, not the pinned image of {INVENTORY} "
            f"({pinned_image!r}): engine and wrapper are validated as one pair")
    elif "@sha256:" not in pinned_image:
        problems.append(
            f"the pinned image {pinned_image!r} of {INVENTORY} is not "
            f"digest-pinned: resticprofile rebuilds its release tags when the "
            f"bundled restic moves, so only the content digest is stable")
    if "depends_on" in service:
        problems.append(
            f"the {SERVICE} service declares depends_on: inspecting, checking "
            f"and listing a repository must work without Django or Redis")
    if service.get("restart") != "no":
        problems.append(
            f"restart is {service.get('restart')!r}, not \"no\": a runner "
            f"which cannot reach its repository must fail once, not loop "
            f"against it")
    if "networks" in service:
        problems.append(
            f"the {SERVICE} service joins {service['networks']}: it belongs on "
            f"no application network, it talks to storage and nothing else")
    if service.get("privileged"):
        problems.append(f"the {SERVICE} service is privileged")
    for key in (service.get("environment") or {}):
        if SECRET_ENV.search(str(key)):
            problems.append(
                f"the environment of the {SERVICE} service carries "
                f"{key}: the repository password arrives as a file bind, never "
                f"as configuration in a tracked file")
    limits = ((service.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    if not limits.get("cpus") or not limits.get("memory"):
        problems.append(
            f"the {SERVICE} service sets no deploy.resources.limits (cpus, "
            f"memory): a check or backup pass must not be able to starve the "
            f"serving stack")
    if service.get("mem_limit") is not None:
        problems.append(
            f"the {SERVICE} service uses mem_limit; this repository bounds its "
            f"runners with deploy.resources.limits (compose_profiles_smoke.py "
            f"owns the mem_limit rule)")
    command = service.get("command")
    words = command if isinstance(command, list) else str(command or "").split()
    lowered = [str(word).lower() for word in words]
    if "check" not in lowered:
        problems.append(
            f"the default command is {words}, not an inspection: `up`-ing the "
            f"profile must never take a backup on its own")
    for verb in MUTATING_COMMAND:
        if verb in lowered:
            problems.append(
                f"the default command runs {verb!r}: mutating the repository "
                f"is an operator decision taken with `run --rm`")
    return problems


def mount_problems(mounts, included):
    """Where the runner reads state from, and what it may write."""
    problems = []
    named = {}
    bound = set()
    for mount in mounts:
        source, target, mode = mount["source"], mount["target"], mount["mode"]
        if SOCKET in source:
            problems.append(
                f"{source} is mounted: the runner has no business asking the "
                f"daemon for anything")
            continue
        variable = next((name for name in OPERATOR_BINDS
                         if source.startswith("${" + name + ":")), None)
        if variable:
            bound.add(variable)
            expected_target, read_only = OPERATOR_BINDS[variable]
            if not source.startswith("${" + variable + ":?"):
                problems.append(
                    f"{source}: {variable} needs a required binding "
                    f"(`${{{variable}:?…}}`), so a missing one refuses the run "
                    f"instead of defaulting somewhere")
            if target != expected_target:
                problems.append(
                    f"{variable} is bound at {target!r}, not "
                    f"{expected_target!r} where the profile looks for it")
            if read_only and mode != "ro":
                problems.append(
                    f"the {variable} bind is writable: the configuration and "
                    f"the credential are read by the runner, never written")
            if not read_only and mode == "ro":
                problems.append(
                    f"the {variable} bind is read-only: the runner has to "
                    f"write its cache and its repository")
            continue
        if source.startswith("/") or source.startswith((".", "~")):
            problems.append(
                f"{source} is a host path written into the overlay: cache, "
                f"repository and configuration are operator-owned locations "
                f"outside the checkout, given through "
                f"{', '.join(OPERATOR_BINDS)}")
        elif target.startswith(SOURCE_MOUNT_PREFIX):
            named[source] = (target, mode)
        else:
            problems.append(
                f"{source} is mounted at {target!r}: the only stack reads the "
                f"runner may take are the include-set volumes under "
                f"{SOURCE_MOUNT_PREFIX}*")
    for variable in OPERATOR_BINDS:
        if variable not in bound:
            problems.append(
                f"no bind is made through {variable}: the operator owns that "
                f"location, the overlay may not substitute a project path")
    missing = sorted(included - set(named))
    if missing:
        problems.append(
            f"the include set of {INVENTORY} is not fully mounted: "
            f"{', '.join(missing)}")
    for volume, (target, mode) in sorted(named.items()):
        if volume not in included:
            problems.append(
                f"{volume} is mounted at {target} but the inventory does not "
                f"include it; the include set has exactly one authority")
        if mode != "ro":
            problems.append(
                f"{volume} is mounted at {target} writable: the backup tool "
                f"never writes to the live state it reads")
    return problems


def profile_problems(profile, pinned_version, mount_targets, evidence):
    """The resticprofile side: no schedule, no secret, only keys the pinned
    engines parse, a retention policy which cannot strand the deployment, and
    a status record to alert on."""
    problems = []
    scheduled = sorted({key for key, _ in walk_keys(profile) if SCHEDULE_KEY.search(key)})
    if scheduled:
        problems.append(
            f"the profile configures {', '.join(scheduled)}: no run is "
            f"scheduled until #1748 verified the lifecycle hooks - the #1746 "
            f"record shows a copy of a live stack restoring corrupted")
    for key, value in walk_keys(profile):
        if SECRET_KEY.search(key) and not FILE_KEY.search(key):
            problems.append(
                f"the profile holds {key} = {str(value)[:20]!r}: a repository "
                f"password in a tracked file is no custody at all")

    documents = profile.get("profiles") or {}
    if set(documents) != {PROFILE_NAME}:
        problems.append(
            f"the profile defines {sorted(documents)}; the overlay's command "
            f"names {PROFILE_NAME}")
        return problems
    body = documents[PROFILE_NAME]

    # resticprofile parses unknown keys into nothing (OtherSections keeps the
    # remainder, OtherFlags squash swallows the rest) and strips unknown restic
    # flags silently, so a fabricated safeguard is invisible at runtime; the
    # evidence file's verified sets are the only thing that catches it.
    unknown = sorted(key for key in (profile.get("global") or {})
                     if key not in set(evidence["verified_global_keys"])
                     | {"version"})
    if unknown:
        problems.append(
            f"global carries {', '.join(unknown)}: resticprofile 0.34.0 has "
            f"no such key ({EVIDENCE}); it would parse into nothing and its "
            f"safeguard never apply")
    allowed = set(evidence["verified_profile_keys"]) | {"global"}
    for section, keys in ((PROFILE_NAME, body),
                          ("backup", body.get("backup") or {})):
        if not isinstance(keys, dict):
            continue
        unknown = sorted(key for key in keys if key not in allowed)
        if unknown:
            problems.append(
                f"{section} carries {', '.join(unknown)}: outside the keys "
                f"resticprofile 0.34.0 parses ({EVIDENCE}); a renamed hook "
                f"or rule never runs, it only reads as configured")

    declared = (profile.get("global") or {}).get("version")
    if str(declared) != pinned_version:
        problems.append(
            f"global.version is {declared!r}, not the pinned {pinned_version!r} "
            f"of {INVENTORY}")
    if str(body.get("password-file") or "") != PASSWORD_TARGET:
        problems.append(
            f"password-file is {body.get('password-file')!r}: the credential is "
            f"the 0600 bind at {PASSWORD_TARGET}")
    if not str(body.get("repository") or "").startswith("/repositories/"):
        problems.append(
            f"repository is {body.get('repository')!r}: it must live under the "
            f"operator's repository bind, never beside the sources or in the "
            f"cache")
    if not str(body.get("cache-dir") or "").startswith("/var/cache/resticprofile"):
        problems.append(
            f"cache-dir is {body.get('cache-dir')!r}: the cache is its own "
            f"location, separate from configuration and repository")
    if not body.get("status-file"):
        problems.append(
            "the profile writes no status-file: the freshness threshold of the "
            "runbook has nothing to read, and a silent failure stays silent")
    if not body.get("tag"):
        problems.append(
            "the profile takes snapshots untagged: which stack a snapshot came "
            "from has to be readable from the snapshot")
    if not body.get("run-after-fail"):
        problems.append(
            "the profile has no run-after-fail hook: a red run has to leave a "
            "trace the operator finds without a custom notifier")

    retention = body.get("retention") or {}
    if not retention:
        problems.append(
            "the profile configures no retention: a repository nobody prunes "
            "is a repository which fills its storage")
    else:
        keep_flags = [key for key in evidence["verified_retention_keys"]
                      if key.startswith("keep-")]
        banned = [key for key in ("force", "unsafe-allow-remove-all",
                                  "keep-policy") if key in retention]
        for key in banned:
            if key == "force":
                problems.append(
                    "retention.force is set: it overrides the safeguards of "
                    "restic forget, the opposite of this add-on's rule")
            elif key == "unsafe-allow-remove-all":
                problems.append(
                    "retention.unsafe-allow-remove-all is set: it is the one "
                    "spelling under which restic forgets snapshots with an "
                    "empty policy - retention never destroys")
            else:
                problems.append(
                    f"retention.{key} is not a rule of restic v0.19.0 "
                    f"({EVIDENCE}): retention is restic's own per-group "
                    f"keep-* policy, and a key it does not have guards nothing")
        unknown = sorted(key for key in retention
                         if key not in set(evidence["verified_retention_keys"])
                         and key not in banned)
        if unknown:
            problems.append(
                f"retention carries {', '.join(unknown)}: outside the rules "
                f"restic v0.19.0 knows ({EVIDENCE}); a renamed keep-* rule "
                f"is silently not a rule at all")
        if not any(key in keep_flags for key in retention):
            problems.append(
                "retention names no keep-* selector: restic forget refuses "
                "an empty policy ('no policy was specified'), so this is a "
                "run which fails after every backup")

    paths = [str(path) for path in (body.get("paths") or [])]
    if not paths:
        problems.append("the profile backs up no path")
    for path in paths:
        if not path.startswith(SOURCE_MOUNT_PREFIX):
            problems.append(
                f"paths holds {path!r}: the profile may read only the "
                f"read-only mounts of the include set under "
                f"{SOURCE_MOUNT_PREFIX}*")
    unread = sorted(set(paths) - mount_targets)
    if unread:
        problems.append(
            f"paths reads {', '.join(unread)}, which the overlay mounts "
            f"nowhere: the profile may read only the read-only mounts of the "
            f"include set")
    unbacked = sorted(mount_targets - set(paths))
    if unbacked:
        problems.append(
            f"the overlay mounts {', '.join(unbacked)} read-only and the "
            f"profile never backs them up: the include set is one list")
    return problems


def pin_problems(pinned_image, evidence):
    """Compose, inventory and evidence must name one and the same image: the
    overlay never repeats the pin, the inventory owns it, and the evidence
    file is what says the inventory's string really is the published digest."""
    recorded = (evidence.get("image") or {}).get("pinned_image")
    if pinned_image != recorded:
        return [f"the pinned image is {pinned_image!r}, the evidence records "
                f"{recorded!r}: the image, its version and its digest are one "
                f"decision recorded once ({EVIDENCE})"]
    return []


def runbook_problems(text, writer_services):
    """The quiesce recipe is the operator's only guide to a safe snapshot, so
    it has to cover every writer the inventory names - a runbook that drifted
    from the inventory quietly teaches a hot copy of a cold-list-missed volume,
    which is exactly what #1746 measured restoring corrupted."""
    problems = []
    stopped = []
    for line in text.splitlines():
        match = STOP_LINE.search(line)
        if match:
            stopped += [name for name in match.group(1).split()
                        if name and name != SERVICE]
    missing = sorted(set(writer_services) - set(stopped))
    if missing:
        problems.append(
            f"the runbook's quiesce recipe never stops {', '.join(missing)}: "
            f"every writer service of {INVENTORY} writes into an included "
            f"volume and must be stopped before restic reads it")
    if stopped and stopped[-1] != "postgis":
        problems.append(
            f"the runbook's quiesce recipe stops {stopped[-1]!r} last, not "
            f"postgis: the database is the volume whose hot copy was measured "
            f"restoring corrupted, so it is quiesced last and checked first")
    if KEEP_POLICY_CLAIM.search(text):
        problems.append(
            "the runbook cites keep-policy, a key resticprofile does not "
            "have: retention is restic's own per-group keep-* policy "
            f"({EVIDENCE})")
    return problems


def container_problems(pinned_image):
    """Ask the pinned image itself the questions only it can answer - gated
    on docker. Nothing here is read as passed on a host without a daemon; the
    evidence file keeps these as pending_live_run until a run says otherwise."""
    if not docker_available():
        return None
    problems = []
    probes = (
        (["docker", "run", "--rm", "--entrypoint", "restic", pinned_image,
          "version"],
         "the bundled restic of the pinned image (its version against the "
         "0.19.0 pairing of the #1746 matrix - the Dockerfile only COPYs a "
         "prebuilt binary, so only a run records what it is)"),
        (["docker", "run", "--rm", "--entrypoint", "ls", pinned_image,
          "/usr/share/zoneinfo/UTC"],
         "the timezone database of the pinned image (the TZ claim of the "
         "overlay)"),
        (["docker", "run", "--rm", "-v",
          f"{ROOT / 'docker/backup'}:/etc/resticprofile:ro", pinned_image,
          "--config", "/etc/resticprofile/resticprofile.yaml", "profiles"],
         "the upstream parse of the shipped profile (resticprofile itself "
         "accepting what the offline key check verified)"),
    )
    for argv, what in probes:
        try:
            run = subprocess.run(argv, capture_output=True, text=True)  # nosec B603
        except OSError as error:  # pragma: no cover - daemon vanished mid-run
            problems.append(f"{what}: docker could not be asked: {error}")
            continue
        if run.returncode != 0:
            problems.append(
                f"{what} failed (exit {run.returncode}): "
                f"{(run.stderr or run.stdout).strip()[:200]}")
    return problems


def tracked_secret_problems(directory=ROOT / "docker/backup"):
    """Nothing credential-shaped may sit beside the profile: the operator keeps
    the password off this host, and a file here reads as if the rule had been
    forgotten rather than moved."""
    problems = []
    if not directory.is_dir():
        return [f"{shown(directory)} is missing"]
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in DOCUMENT_SUFFIXES:
            problems.append(
                f"{shown(path)}: the operator directory holds only "
                f"the profile and its documentation")
        elif CREDENTIAL_FILE.search(path.name):
            problems.append(
                f"{shown(path)}: a credential-shaped file in a "
                f"tracked directory; custody of the password is the operator's, "
                f"off this host")
    return problems


def compose_document(overlay, included):
    """The overlay's service verbatim, with the named volumes the base file
    owns declared around it: the smallest project `docker compose config` can
    resolve, so the credential bindings can be asked about on their own."""
    return {"services": {SERVICE: overlay["services"][SERVICE]},
            "volumes": {name: {} for name in sorted(included)}}


def docker_available():
    return shutil.which("docker") is not None


def clean_environment():
    """No `.env` of the developer's and no inherited backup variable may answer
    a question about what happens when the operator forgot one."""
    return {key: value for key, value in os.environ.items()
            if key not in ("COMPOSE_FILE", "COMPOSE_PROFILES")
            and not key.startswith("MRMAP_BACKUP_")}


def compose_config(document, environment):
    """`docker compose config` of a throw-away project, as (exit code, output)."""
    with tempfile.TemporaryDirectory(prefix="mrmap-backup-smoke-") as workdir:
        (Path(workdir) / "docker-compose.yml").write_text(
            yaml.safe_dump(document, sort_keys=False))
        run = subprocess.run(  # nosec B603 - a fixed argv over a project of our making
            ["docker", "compose", "-f", "docker-compose.yml",
             "--profile", GATE, "config", "--format", "json"],
            capture_output=True, text=True, cwd=workdir, env=environment)
    return run.returncode, (run.stderr or run.stdout).strip()


def credential_checks(overlay, included):
    """The two answers #1747 asks of a missing credential: without it the run
    is refused and says which variable; with it the project resolves."""
    if not docker_available():
        return None
    document = compose_document(overlay, included)
    problems = []
    code, output = compose_config(document, clean_environment())
    if code == 0:
        problems.append(
            "docker compose config resolved the runner with none of "
            f"{', '.join(OPERATOR_BINDS)} set: a missing credential has to "
            f"refuse the run, not start an unusable container")
    else:
        unnamed = [variable for variable in OPERATOR_BINDS
                   if variable not in output]
        if unnamed:
            problems.append(
                f"the refused run reports {output[:120]!r}, which names none of "
                f"{', '.join(unnamed)}: a required binding has to say which "
                f"variable the operator forgot")
    filled = clean_environment()
    for variable, (target, _) in OPERATOR_BINDS.items():
        filled[variable] = target
    code, output = compose_config(document, filled)
    if code != 0:
        problems.append(
            "docker compose config of the runner failed with every operator "
            f"variable set: {output[:200]!r}")
    return problems


def stack_check():
    """The whole stack with the overlay layered and the profile on, resolved by
    Compose itself. compose_profiles_smoke.py is the authority on which
    services that set holds; the question here is only whether the stack still
    resolves at all with the add-on present."""
    if not docker_available():
        return None
    environment = clean_environment()
    environment["COMPOSE_PROFILES"] = GATE
    run = subprocess.run(  # nosec B603 - a fixed argv over the checkout's own files
        ["docker", "compose", "-f", BASE, "-f", OVERLAY,
         "--profile", GATE, "config", "--no-interpolate", "--format", "json"],
        capture_output=True, text=True, cwd=ROOT, env=environment)
    if run.returncode != 0:
        return [f"docker compose config of {BASE} + {OVERLAY} failed: "
                f"{(run.stderr or run.stdout).strip()[:200]}"]
    try:
        resolved = json.loads(run.stdout)
    except json.JSONDecodeError:
        return [f"docker compose config of {BASE} + {OVERLAY} printed no "
                f"parsable JSON"]
    if not (resolved.get("services") or {}).get(SERVICE):
        return [f"the {GATE} profile of {BASE} + {OVERLAY} resolves without a "
                f"{SERVICE} service"]
    return []


def main():
    try:
        pinned, pinned_image, included, writer_services = load_inventory()
        evidence = load_evidence()
        base = load_yaml(ROOT / BASE)
        overlay = load_yaml(ROOT / OVERLAY)
        profile = load_yaml(ROOT / PROFILE)
        runbook = (ROOT / RUNBOOK).read_text(encoding="utf-8")
    except (HarnessError, OSError) as error:
        print(f"harness: {error}", file=sys.stderr)
        return 2

    problems = overlay_problems(overlay, base)
    problems += pin_problems(pinned_image, evidence)
    problems += runbook_problems(runbook, writer_services)
    mounts = []
    service = (overlay.get("services") or {}).get(SERVICE)
    if service:
        problems += service_problems(service, pinned_image)
        mounts = mount_list(service)
        problems += mount_problems(mounts, included)
        targets = {mount["target"] for mount in mounts
                   if mount["target"].startswith(SOURCE_MOUNT_PREFIX)}
        problems += profile_problems(profile, pinned, targets, evidence)
    problems += tracked_secret_problems()

    checks = (("credential bindings",
               credential_checks(overlay, included) if service else None),
              ("stack resolution", stack_check()),
              ("container probes", container_problems(pinned_image)))
    skipped = [label for label, result in checks if result is None]
    for _, result in checks:
        problems += result or []

    for problem in problems:
        print(f"FAIL  {problem}")
    if skipped:
        print(f"SKIPPED  no docker on this host: {', '.join(skipped)} not asked")
    if problems:
        print(f"{len(problems)} backup add-on violation(s)")
        return 1
    print(f"the backup add-on of #1747 keeps its gate, its "
          f"{len(mounts)} mount(s), its pinned runner and its unconfigured "
          f"schedule")
    return 0


if __name__ == "__main__":
    sys.exit(main())

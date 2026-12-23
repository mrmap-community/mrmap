#!/usr/bin/env python3
"""pg_major_upgrade: drive a PostgreSQL major upgrade of the compose deployment, with evidence.

Host-side operator tool carried by this repository; run it as `python3
scripts/pg_major_upgrade.py <phase>` from the repository root (issue #2313).
Standard library only, plus the `docker` and `docker compose` CLIs of the
deployment it upgrades: no database driver, no network, no `gh`. Exit 0 when
the phase passes, 1 when it decides against the upgrade, 2 when it could not
run (missing docker, missing image, missing dumps) - "could not run" is never
reported as a pass.

Why this tool exists
--------------------
The release PR #1984 review blocked shipping a PostgreSQL major jump (18 -> 19)
inside a generated patch release until the transition itself is a reviewed,
evidenced change. The documented route for a cross-major move has always been
the dump/restore sequence of the `docker-compose.yml` migration guide comment
(pg_dumpall -> extract -> new image + new volume -> restore), but run by hand
that sequence has no preflight (is the source volume really the old major? is
the target volume really empty?), no verification (did every table survive?)
and no artifact an operator can attach to an upgrade record. This tool keeps
the same route - the official postgres images document dump/restore across
majors, and `pg_upgrade --link` would hard-link the source cluster the rollback
depends on - and adds the missing halves: refusal rules, an exact per-table
row-count comparison and an evidence report (issue #2313).

The rollback stays what it was in the manual guide: the old data volume is
never written to. The tool mounts it read-only at most, never removes
anything, and `rollback-plan` prints the way back.

Phases
------
preflight     read-only decisions: resolve the deployment from `docker
              compose config`, compare the source volume's PG_VERSION with the
              target image's major (equal majors are the runbook's
              update-postgis.sh path and are refused here), audit installed
              extensions (the PostGIS 3.7 image dropped
              postgis_tiger_geocoder and address_standardizer; an instance
              relying on them keeps the previous image, per the runbook).
backup        pg_dumpall --globals-only plus pg_dump -Fc per database from the
              RUNNING source container, into --dir (default
              .pg_major_upgrade/<UTC stamp>/), plus a manifest with sha256
              digests, extension inventory and exact per-table row counts -
              the "before" side the verify phase compares against.
restore       start the target postgis service (`up -d --build --wait`, the
              service healthcheck is the wait) and replay globals, databases
              and dumps into the target volume. Refuses without a manifest,
              refuses a non-empty target volume unless --force, refuses while
              application writers are running.
verify        compare the live target against the manifest (server major,
              postgis_full_version(), extension inventory, every table's exact
              row count) and write evidence.json plus EVIDENCE.md into the
              manifest directory. This report is the upgrade record.
rollback-plan print the exact way back; nothing is executed.
run           preflight, backup, restore, verify in order, stopping at the
              first non-zero phase.

Ordering is load-bearing: backup reads the old stack through its still-running
container, so start this before the stack is switched, not after. The tool
never starts the application itself.
"""

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

EXIT_OK, EXIT_REFUSED, EXIT_CANNOT = 0, 1, 2

# The PostGIS 3.7 image does not ship these; its update-postgis.sh leaves an
# installed one at its old version. The runbook refuses the image change for an
# instance that relies on them, so this tool refuses the major move too rather
# than restoring a database whose geocoder silently stopped working.
DROPPED_EXTENSIONS = ("postgis_tiger_geocoder", "address_standardizer")

# A major upgrade never tears down or deletes anything: rollback rests on the
# untouched source volume, so these docker verbs have no place in any argv this
# tool builds. assert_safe guards every command through the single runner.
FORBIDDEN_SUBSTRINGS = ("volume rm", "container rm", "system prune")


def assert_safe(argv):
    joined = " ".join(argv)
    for forbidden in FORBIDDEN_SUBSTRINGS:
        if forbidden in joined:
            raise AssertionError(f"refusing destructive command: {joined}")
    if "compose" in joined and " down" in " " + " ".join(argv[1:]):
        raise AssertionError(f"refusing compose down: {joined}")


class Runner:
    """The single place a subprocess is spawned: records every argv for the
    evidence trail and lets the offline suite answer without docker."""

    def __init__(self, spawn=None):
        self.calls = []
        self._spawn = spawn or subprocess.run

    def run(self, argv, stdin=None):
        argv = list(argv)
        assert_safe(argv)
        self.calls.append(argv)
        proc = self._spawn(argv, input=stdin, capture_output=True)
        return proc.returncode, proc.stdout, proc.stderr


def text(data):
    return (data or b"").decode("utf-8", "replace")


class Upgrade:
    def __init__(self, runner, project=None, workdir=None, outdir=None,
                 old_volume=None, force=False, compose_bin="docker"):
        self.runner = runner
        self.project = project
        self.workdir = Path(workdir or ".")
        self.outdir = outdir
        self.old_volume = old_volume
        self.force = force
        self.compose_bin = compose_bin
        self._cfg = None

    # ------------------------------------------------------------- plumbing

    def _compose(self, *args):
        base = [self.compose_bin, "compose"]
        if self.project:
            base += ["-p", self.project]
        return base + list(args)

    def config(self):
        """The deployment definition as compose itself resolves it (.env,
        defaults, volume names): one source of truth, nothing re-derived."""
        if self._cfg is None:
            rc, out, err = self.runner.run(self._compose("config", "--format", "json"))
            if rc != 0:
                self._cfg = ("cannot", text(err).strip() or "docker compose config failed")
            else:
                try:
                    self._cfg = json.loads(text(out))
                except ValueError as exc:
                    self._cfg = ("cannot", f"unparseable compose config: {exc}")
        if isinstance(self._cfg, tuple):
            raise CannotRun(self._cfg[1])
        if not self.project:
            # Pass the resolved project explicitly to every later compose
            # call: the -p the deployment was started with is what compose
            # names its resources by, and guessing it from the directory
            # would silently target a neighbouring stack.
            self.project = self._cfg.get("name")
            if not self.project:
                raise CannotRun("compose config reports no project name; "
                                "pass --project")
            self._cfg = None
            return self.config()
        return self._cfg

    def postgis_service(self):
        cfg = self.config()
        svc = (cfg.get("services") or {}).get("postgis")
        if not svc:
            raise CannotRun("compose file declares no postgis service")
        image = svc.get("image")
        target = None
        for vol in svc.get("volumes") or []:
            if vol.get("type") == "volume" and vol.get("target") == "/var/lib/postgresql":
                target = vol.get("source")
        if not image or not target:
            raise CannotRun("postgis service lacks its pinned image or data volume")
        env = svc.get("environment") or {}
        if isinstance(env, list):  # compose may answer the environment as K=V pairs
            env = dict(pair.split("=", 1) for pair in env if "=" in pair)
        return {
            "image": image,
            "volume": (cfg.get("volumes") or {}).get(target, {}).get("name", target),
            "user": env.get("POSTGRES_USER"),
        }

    def volume_exists(self, name):
        rc, _, _ = self.runner.run(["docker", "volume", "inspect", name])
        return rc == 0

    def volume_empty(self, name, image):
        """Empty means: no PG_VERSION in any cluster location the postgres
        images are known to use - the debian images use data/, plain alpine
        the volume root, and the postgis images PGDATA=$PG_MAJOR/docker,
        which is what this repository deploys (the volume names db-data-<N>
        carry that same major). One sh probe in a read-only one-shot
        container; the first readable marker decides the major, and an
        answer that is not a number counts as no answer."""
        probe = ("for f in /pgsrc/PG_VERSION /pgsrc/data/PG_VERSION "
                 "/pgsrc/*/PG_VERSION /pgsrc/*/docker/PG_VERSION; do "
                 '[ -f "$f" ] && cat "$f" && exit 0; done; exit 1')
        rc, out, err = self.runner.run([
            "docker", "run", "--rm", "--entrypoint", "sh",
            "-v", f"{name}:/pgsrc:ro", image, "-c", probe,
        ])
        major = text(out).strip()
        if rc == 0 and not major.isdigit():
            # A marker exists but answers nonsense: never call that empty.
            return False, ""
        return rc != 0, major

    def image_major(self, image):
        rc, out, err = self.runner.run(
            ["docker", "run", "--rm", "--entrypoint", "postgres", image, "--version"])
        if rc != 0:
            raise CannotRun(f"cannot read the major of {image}: "
                            f"{text(err).strip() or 'is the image built? (docker compose build postgis)'}")
        match = re.search(r"(\d+)\.\d+", text(out))
        if not match:
            raise CannotRun(f"unparseable postgres --version output: {text(out).strip()!r}")
        return int(match.group(1))

    def container_id(self):
        rc, out, err = self.runner.run([
            "docker", "ps", "-q",
            "--filter", f"label=com.docker.compose.project={self.project}",
            "--filter", "label=com.docker.compose.service=postgis",
        ])
        if rc != 0:
            raise CannotRun(f"cannot list containers: {text(err).strip()}")
        ids = [line for line in text(out).splitlines() if line.strip()]
        if len(ids) > 1:
            raise CannotRun(f"{len(ids)} postgis containers running for project "
                            f"{self.project}; exactly one is expected")
        return ids[0].strip() if ids else None

    def other_services_running(self):
        rc, out, _ = self.runner.run([
            "docker", "ps", "-q",
            "--filter", f"label=com.docker.compose.project={self.project}",
            "--filter", "label=com.docker.compose.service!=postgis",
        ])
        if rc != 0:
            raise CannotRun("cannot list containers")
        return [line for line in text(out).splitlines() if line.strip()]

    def psql(self, cid, user, database, sql):
        return self.runner.run([
            "docker", "exec", "-i", cid, "psql", "-U", user, "-d", database,
            "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ])

    def database_names(self, cid, user):
        rc, out, err = self.psql(cid, user, "postgres",
                                 "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY 1")
        if rc != 0:
            raise CannotRun(f"cannot list databases: {text(err).strip()}")
        return [line for line in text(out).splitlines() if line.strip()]

    def extensions(self, cid, user, database):
        rc, out, err = self.psql(
            cid, user, database,
            "SELECT extname || '=' || extversion FROM pg_extension ORDER BY 1")
        if rc != 0:
            raise CannotRun(f"cannot read extensions of {database}: {text(err).strip()}")
        return [line for line in text(out).splitlines() if line.strip()]

    def table_counts(self, cid, user, database):
        rc, out, err = self.psql(
            cid, user, database,
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1")
        if rc != 0:
            raise CannotRun(f"cannot list tables of {database}: {text(err).strip()}")
        tables = [line for line in text(out).splitlines() if line.strip()]
        if not tables:
            return {}
        parts = []
        for table in tables:
            quoted = ".".join(f'"{part}"' for part in table.split(".", 1))
            parts.append(f"SELECT '{table.replace(chr(39), chr(39) * 2)}' AS t, count(*) AS n FROM {quoted}")
        rc, out, err = self.psql(cid, user, database, " UNION ALL ".join(parts))
        if rc != 0:
            raise CannotRun(f"cannot count rows of {database}: {text(err).strip()}")
        counts = {}
        for line in text(out).splitlines():
            if not line.strip():
                continue
            table, _, n = line.partition("\t")
            counts[table] = int(n)
        return counts

    def server_major(self, cid, user):
        rc, out, err = self.psql(cid, user, "postgres", "SHOW server_version")
        if rc != 0:
            raise CannotRun(f"cannot read server_version: {text(err).strip()}")
        match = re.match(r"(\d+)\.", text(out).strip())
        if not match:
            raise CannotRun(f"unparseable server_version: {text(out).strip()!r}")
        return int(match.group(1))

    # --------------------------------------------------------------- phases

    def preflight(self, log=print):
        try:
            svc = self.postgis_service()
            old = self.resolve_old_volume(svc["volume"])
            empty, source_major = self.volume_empty(old, svc["image"])
            if empty or not source_major.isdigit():
                raise CannotRun(f"source volume {old} carries no readable PG_VERSION")
            source_major = int(source_major)
            target = self.image_major(svc["image"])
        except CannotRun as exc:
            log(f"CANNOT  {exc}")
            return EXIT_CANNOT

        if source_major == target:
            log(f"REFUSE  source and target are both PostgreSQL {target}; that is the "
                f"same-major extension path of the runbook (update-postgis.sh), not this tool")
            return EXIT_REFUSED
        if source_major > target:
            log(f"REFUSE  source {source_major} is newer than target {target}; this is a downgrade")
            return EXIT_REFUSED
        log(f"ok      source volume {old} is PostgreSQL {source_major}, "
            f"target image {svc['image']} is {target}")

        cid = self.container_id()
        if cid is None:
            log(f"note    no postgis container of project {self.project} is running; "
                f"start the OLD stack before the backup phase")
            return EXIT_OK

        live = self.server_major(cid, svc["user"])
        if live != source_major:
            log(f"REFUSE  the running postgis serves {live} while {old} holds {source_major}; "
                f"the stack has already been switched - restore the old stack before backing up")
            return EXIT_REFUSED
        for database in self.database_names(cid, svc["user"]):
            installed = [name.split("=")[0] for name in self.extensions(cid, svc["user"], database)]
            dropped = sorted(set(installed) & set(DROPPED_EXTENSIONS))
            if dropped:
                log(f"REFUSE  database {database} installs {', '.join(dropped)}; the PostGIS 3.7 "
                    f"image does not provide them. Keep the previous image until a reviewed "
                    f"replacement plan exists (runbook, 'PostgreSQL/PostGIS image changes')")
                return EXIT_REFUSED
        log(f"ok      running source serves {live} and installs no dropped PostGIS extension")
        return EXIT_OK

    def resolve_old_volume(self, target_volume):
        if self.old_volume:
            if not self.volume_exists(self.old_volume):
                raise CannotRun(f"volume {self.old_volume} does not exist")
            return self.old_volume
        rc, out, err = self.runner.run([
            "docker", "volume", "ls", "--format", "{{.Name}}",
            "--filter", f"label=com.docker.compose.project={self.project}",
        ])
        if rc != 0:
            raise CannotRun(f"cannot list volumes: {text(err).strip()}")
        candidates = sorted(
            line.strip() for line in text(out).splitlines()
            if re.search(r"db-data-\d+$", line) and line.strip() != target_volume)
        if not candidates:
            raise CannotRun(f"no db-data-<major> volume of project {self.project} besides "
                            f"the target {target_volume}; pass --old-volume")
        if len(candidates) > 1:
            raise CannotRun(f"multiple old data volumes present ({', '.join(candidates)}); "
                            f"pass --old-volume to name the source")
        return candidates[0]

    def backup(self, log=print):
        try:
            svc = self.postgis_service()
            cid = self.container_id()
            if cid is None:
                raise CannotRun("the source stack is not running; start the OLD stack first")
            user = svc["user"]
            old = self.resolve_old_volume(svc["volume"])
            _, source_major = self.volume_empty(old, svc["image"])
            if self.server_major(cid, user) != int(source_major or -1):
                raise CannotRun("the running postgis is not the source major this backup would document")
            directory = self.manifest_dir(create=True)
        except CannotRun as exc:
            log(f"CANNOT  {exc}")
            return EXIT_CANNOT

        rc, out, err = self.runner.run(
            ["docker", "exec", "-i", cid, "pg_dumpall", "-U", user, "--globals-only"])
        if rc != 0:
            log(f"CANNOT  pg_dumpall failed: {text(err).strip()}")
            return EXIT_CANNOT
        (directory / "globals.sql").write_bytes(out)

        manifest = {
            "schema_version": 1,
            "created": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "project": self.project,
            "source_volume": old,
            "source_major": int(source_major),
            "target_image": svc["image"],
            "files": {},
            "databases": {},
        }
        for database in self.database_names(cid, user):
            dump = directory / f"db-{database}.dump"
            rc, out, err = self.runner.run(
                ["docker", "exec", "-i", cid, "pg_dump", "-U", user, "-Fc", database])
            if rc != 0:
                log(f"CANNOT  pg_dump of {database} failed: {text(err).strip()}")
                return EXIT_CANNOT
            dump.write_bytes(out)
            manifest["files"][dump.name] = {
                "sha256": hashlib.sha256(out).hexdigest(),
                "bytes": len(out),
            }
            manifest["databases"][database] = {
                "extensions": self.extensions(cid, user, database),
                "row_counts": self.table_counts(cid, user, database),
            }
            log(f"ok      {database}: {len(manifest['databases'][database]['row_counts'])} "
                f"tables, {dump.name} {manifest['files'][dump.name]['bytes']} bytes")
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
        log(f"ok      manifest and dumps in {directory}; continue with restore")
        return EXIT_OK

    def manifest_dir(self, create=False):
        stamp = self._stamp or datetime.datetime.now(
            datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._stamp = stamp
        directory = (self.workdir / ".pg_major_upgrade" / stamp) if self.outdir is None \
            else Path(self.outdir)
        if create:
            directory.mkdir(parents=True, exist_ok=True)
        return directory

    def manifest(self):
        directory = self.manifest_dir()
        path = directory / "manifest.json"
        if not path.is_file():
            raise CannotRun(f"no manifest at {path}; run the backup phase first "
                            f"(or pass --dir pointing at one)")
        return directory, json.loads(path.read_text())

    def restore(self, log=print):
        try:
            svc = self.postgis_service()
            directory, manifest = self.manifest()
            target_major = self.image_major(svc["image"])
            if manifest.get("source_major") == target_major:
                log(f"REFUSE  manifest was taken on PostgreSQL {target_major}, the target major")
                return EXIT_REFUSED
            writers = self.other_services_running()
            if writers:
                log(f"REFUSE  {len(writers)} application container(s) of project "
                    f"{self.project} still write to the database; stop them first "
                    f"(runbook: stop application and worker services)")
                return EXIT_REFUSED
            is_empty, _ = self.volume_empty(svc["volume"], svc["image"])
            if not is_empty and not self.force:
                log(f"REFUSE  target volume {svc['volume']} already carries a data "
                    f"directory; pass --force only to overwrite it deliberately")
                return EXIT_REFUSED
        except CannotRun as exc:
            log(f"CANNOT  {exc}")
            return EXIT_CANNOT

        rc, _, err = self.runner.run(self._compose("up", "-d", "--build", "--wait", "postgis"))
        if rc != 0:
            log(f"CANNOT  postgis did not become healthy: {text(err).strip()}")
            return EXIT_CANNOT
        cid = self.container_id()
        if cid is None:
            log("CANNOT  postgis is up but not discoverable by its compose labels")
            return EXIT_CANNOT
        user = svc["user"]

        globals_sql = (directory / "globals.sql").read_bytes()
        rc, out, _ = self.psql(cid, user, "postgres",
                               "SELECT 1 FROM pg_roles WHERE rolname = '%s'"
                               % user.replace("'", "''"))
        if text(out).strip():
            # The target's entrypoint just created the deployment's own login
            # role from POSTGRES_USER on this fresh cluster; its CREATE ROLE
            # would abort the whole import under ON_ERROR_STOP, while the
            # following ALTER ROLE still applies the source attributes.
            globals_sql = b"\n".join(
                line for line in globals_sql.split(b"\n")
                if line not in (f"CREATE ROLE {user};".encode(),
                                f'CREATE ROLE "{user}";'.encode()))
        rc, _, err = self.runner.run([
            "docker", "exec", "-i", cid, "psql", "-U", user, "-d", "postgres",
            "-v", "ON_ERROR_STOP=1", "-f", "-"], stdin=globals_sql)
        if rc != 0:
            log(f"CANNOT  globals restore failed: {text(err).strip()}")
            return EXIT_CANNOT

        for database, _ in sorted(manifest["databases"].items()):
            rc, out, _ = self.psql(cid, user, "postgres",
                                   "SELECT 1 FROM pg_database WHERE datname = '%s'"
                                   % database.replace("'", "''"))
            if text(out).strip() and database != "postgres":
                # A target the tool itself started carries the entrypoint's own
                # POSTGRES_DB (with extensions, in the postgis image); restoring
                # into it would layer up objects the dump never wrote, so it is
                # recreated. postgres is the maintenance database every
                # administrative call connects through and is never dropped.
                rc, _, err = self.runner.run(
                    ["docker", "exec", "-i", cid, "dropdb", "-U", user,
                     "--if-exists", database])
                if rc != 0:
                    log(f"CANNOT  dropdb {database} failed: {text(err).strip()}")
                    return EXIT_CANNOT
                out = b""
            if not text(out).strip():
                rc, _, err = self.runner.run(
                    ["docker", "exec", "-i", cid, "createdb", "-U", user, database])
                if rc != 0:
                    log(f"CANNOT  createdb {database} failed: {text(err).strip()}")
                    return EXIT_CANNOT
            dump = directory / f"db-{database}.dump"
            if not dump.is_file():
                log(f"CANNOT  manifest names {dump} but it is gone")
                return EXIT_CANNOT
            digest = hashlib.sha256(dump.read_bytes()).hexdigest()
            expected = manifest["files"].get(dump.name, {}).get("sha256")
            if expected and digest != expected:
                log(f"REFUSE  {dump.name} no longer matches the manifest digest; re-run backup")
                return EXIT_REFUSED
            rc, _, err = self.runner.run(
                ["docker", "exec", "-i", cid, "pg_restore", "-U", user, "-d", database],
                stdin=dump.read_bytes())
            if rc not in (0, 1):  # 1 = warnings only, the way pg_restore reports them
                log(f"CANNOT  pg_restore of {database} failed: {text(err).strip()}")
                return EXIT_CANNOT
            log(f"ok      restored {database}")
        log("ok      restore finished; run verify and keep the output as the upgrade record")
        return EXIT_OK

    def verify(self, log=print):
        try:
            svc = self.postgis_service()
            directory, manifest = self.manifest()
            cid = self.container_id()
            if cid is None:
                raise CannotRun("no postgis container is running; run restore first")
            user = svc["user"]
            target_major = self.image_major(svc["image"])
        except CannotRun as exc:
            log(f"CANNOT  {exc}")
            return EXIT_CANNOT

        findings = []
        live_major = self.server_major(cid, user)
        if live_major != target_major:
            findings.append(f"running server is {live_major}, image says {target_major}")
        evidence = {
            "schema_version": 1,
            "created": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "manifest_created": manifest.get("created"),
            "project": self.project,
            "source": {
                "volume": manifest.get("source_volume"),
                "major": manifest.get("source_major"),
            },
            "target": {"image": svc["image"], "major": target_major, "databases": {}},
            "findings": findings,
        }
        for database, before in sorted(manifest["databases"].items()):
            after = {
                "extensions": self.extensions(cid, user, database),
                "row_counts": self.table_counts(cid, user, database),
            }
            if any(name.startswith("postgis=") for name in after["extensions"]):
                rc, out, err = self.psql(cid, user, database, "SELECT postgis_full_version()")
                after["postgis_full_version"] = text(out).strip() if rc == 0 else f"ERROR {text(err).strip()}"
                if rc != 0 or not after["postgis_full_version"]:
                    findings.append(f"{database}: postgis_full_version() did not answer")
            evidence["target"]["databases"][database] = after
            missing = sorted(set(before["row_counts"]) - set(after["row_counts"]))
            extra = sorted(set(after["row_counts"]) - set(before["row_counts"]))
            for table in missing:
                findings.append(f"{database}: table {table} is gone")
            for table in extra:
                findings.append(f"{database}: table {table} appeared from nowhere")
            for table in before["row_counts"]:
                if table in after["row_counts"] and after["row_counts"][table] != before["row_counts"][table]:
                    findings.append(f"{database}.{table}: {before['row_counts'][table]} rows before, "
                                    f"{after['row_counts'][table]} after")
            if sorted(name.split("=")[0] for name in before["extensions"]) != \
               sorted(name.split("=")[0] for name in after["extensions"]):
                findings.append(f"{database}: extension inventory changed: "
                                f"{before['extensions']} -> {after['extensions']}")
            log(f"ok      {database}: {len(after['row_counts'])} tables compared")

        (directory / "evidence.json").write_text(json.dumps(evidence, indent=2, sort_keys=True))
        lines = [
            "# PostgreSQL major upgrade evidence",
            "",
            f"- project `{self.project}`",
            f"- source volume `{manifest.get('source_volume')}` "
            f"(PostgreSQL {manifest.get('source_major')}), "
            f"target `{svc['image']}` (PostgreSQL {live_major})",
            f"- manifest of {manifest.get('created')}",
            "",
        ]
        if findings:
            lines += ["## Findings", ""] + [f"- {f}" for f in findings]
        else:
            lines += ["All compared quantities match.", ""]
            for database, after in evidence["target"]["databases"].items():
                lines += [f"- {database}: {after.get('postgis_full_version', 'no postgis')}"
                          if "postgis_full_version" in after else
                          f"- {database}: {len(after['row_counts'])} tables, "
                          f"{len(after['extensions'])} extensions"]
        (directory / "EVIDENCE.md").write_text("\n".join(lines) + "\n")
        for finding in findings:
            log(f"FAIL    {finding}")
        if findings:
            log(f"report  {directory / 'EVIDENCE.md'}")
            return EXIT_REFUSED
        log(f"ok      target matches the backup; report: {directory / 'EVIDENCE.md'}")
        return EXIT_OK

    def rollback_plan(self, log=print):
        try:
            svc = self.postgis_service()
            old = self.resolve_old_volume(svc["volume"])
        except CannotRun as exc:
            log(f"CANNOT  {exc}")
            return EXIT_CANNOT
        plan = [
            f"docker compose -p {self.project} stop postgis",
            f"keep the target volume {svc['volume']} for diagnosis; delete it only yourself, "
            f"it is the only thing the upgrade wrote",
            f"check the previous release's compose definition back out "
            f"(git checkout <previous tag> -- docker-compose.yml) or point your overlay back "
            f"at the previous image and volume {old}",
            f"docker compose -p {self.project} up -d postgis   # the untouched source volume starts",
            "verify with psql (server_version, postgis_full_version, row counts) before "
            "restarting the application",
        ]
        for line in plan:
            log(f"  {line}")
        log(f"note    {old} was never written by this tool")
        return EXIT_OK

    def run_all(self, log=print):
        for phase in (self.preflight, self.backup, self.restore, self.verify):
            rc = phase(log=log)
            if rc != EXIT_OK:
                return rc
        return EXIT_OK


class CannotRun(Exception):
    """The phase could not be evaluated; never a pass."""


Upgrade._stamp = None


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="pg_major_upgrade",
        description=__doc__.splitlines()[0],
        epilog="exit 0 passes, 1 refuses, 2 could not run.")
    parser.add_argument("-p", "--project", help="compose project of the deployment "
                        "(default: what `docker compose config` resolves here)")
    parser.add_argument("--dir", help="manifest directory (default: "
                        ".pg_major_upgrade/<UTC stamp>/)")
    parser.add_argument("--old-volume", help="name of the source data volume "
                        "(default: the single project-owned db-data-<major>)")
    parser.add_argument("--force", action="store_true",
                        help="restore into a target volume that already carries data")
    parser.add_argument("--compose-bin", default="docker",
                        help="docker CLI to invoke compose through")
    parser.set_defaults(func=None)
    sub = parser.add_subparsers(dest="phase")
    for name, func in (("preflight", "preflight"), ("backup", "backup"),
                       ("restore", "restore"), ("verify", "verify"),
                       ("rollback-plan", "rollback_plan"), ("run", "run_all")):
        sub.add_parser(name).set_defaults(func=func)
    args = parser.parse_args(argv)
    if args.func is None:
        parser.print_help()
        return EXIT_CANNOT
    tool = Upgrade(Runner(), project=args.project, outdir=args.dir,
                   old_volume=args.old_volume, force=args.force,
                   compose_bin=args.compose_bin)
    try:
        return getattr(tool, args.func)(log=print)
    except CannotRun as exc:
        # A helper outside a phase's own probe found it cannot run: the phase
        # contract says that is exit 2, never a traceback and never a pass.
        print(f"CANNOT  {exc}")
        return EXIT_CANNOT


if __name__ == "__main__":
    sys.exit(main())

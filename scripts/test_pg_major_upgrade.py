#!/usr/bin/env python3
"""Offline checks for scripts/pg_major_upgrade.py (issue #2313).

Run from the repository root: `python3 scripts/pg_major_upgrade.py <phase>`
is the tool, `python3 scripts/test_pg_major_upgrade.py` checks it. Needs no
docker, no network and no gh: every command the tool would hand to the docker
CLI is answered by a stub, so the exit-code contract (0 pass, 1 refuse, 2
cannot run), the refusal rules and the command ORDER can be walked through
completely - including the safety property the whole tool rests on: the
source volume is only ever mounted read-only and no destructive docker verb
ever leaves the runner.

The wiring half reads docker-compose.yml, the operator runbook and the agent
reference as text (PyYAML is not a stdlib dependency), because a migration
guide that still only knows the hand copy is the failure mode this issue set
out to close.

Exit 0 when every check passed, 1 otherwise.
"""

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import types
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

_spec = importlib.util.spec_from_file_location("pg_major_upgrade", SCRIPTS / "pg_major_upgrade.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

RESULTS = []
ANY = object()


class Prefix(str):
    """A key entry that matches by prefix, for the free-form SQL argument."""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


class Stub:
    """Answers canned argv (entries may contain ANY and Prefix), records every call."""

    def __init__(self, table, default=(0, b"", b"")):
        # Last entry wins: base tables come first, per-test overrides are appended.
        self.table = list(table)[::-1]
        self.default = default
        self.calls = []
        self.inputs = []
        self.misses = []

    def __call__(self, argv, input=None, capture_output=True):
        self.calls.append(list(argv))
        self.inputs.append((list(argv), input))
        for key, value in self.table:
            if len(key) != len(argv):
                continue
            if all(k is ANY or (isinstance(k, Prefix) and a.startswith(k)) or k == a
                   for k, a in zip(key, argv)):
                rc, out, err = value if len(value) == 3 else (value, b"", b"")
                return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        self.misses.append(list(argv))
        rc, out, err = self.default if len(self.default) == 3 else (self.default, b"", b"")
        return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)


IMAGE = "mrmap-postgis:19-3.7-w1"
OLD_VOL = "proj_db-data-18"
NEW_VOL = "proj_db-data-19"
OLD_CID = "oldcid"
NEW_CID = "newcid"
DB = "mrmap"


def compose_json():
    return json.dumps({
        "name": "proj",
        "services": {"postgis": {
            "image": IMAGE,
            "volumes": [{"type": "volume", "source": "db-data-19",
                         "target": "/var/lib/postgresql"}],
            "environment": {"POSTGRES_USER": "mrmap"},
        }},
        "volumes": {"db-data-19": {"name": NEW_VOL}},
    }).encode()


CONFIG_CALLS = [
    (("docker", "compose", "config", "--format", "json"), (0, compose_json(), b"")),
    (("docker", "compose", "-p", "proj", "config", "--format", "json"),
     (0, compose_json(), b"")),
]

VOLUME_LS_OLD = (("docker", "volume", "ls", "--format", "{{.Name}}",
                  "--filter", "label=com.docker.compose.project=proj"),
                 (0, f"{OLD_VOL}\n".encode(), b""))
INSPECT_OLD = (("docker", "volume", "inspect", OLD_VOL), (0, b"[]", b""))
INSPECT_NEW_ABSENT = (("docker", "volume", "inspect", NEW_VOL), (1, b"", b"No such volume"))

def volume_probe_key(volume):
    return ("docker", "run", "--rm", "--entrypoint", "sh",
            "-v", f"{volume}:/pgsrc:ro", IMAGE, "-c", Prefix("for f in /pgsrc/"))


PGVERSION_OLD = (volume_probe_key(OLD_VOL), (0, b"18\n", b""))
PGVERSION_NEW_EMPTY = (volume_probe_key(NEW_VOL), (1, b"", b"No such file"))
PGVERSION_NEW_FILLED = (volume_probe_key(NEW_VOL), (0, b"19\n", b""))
IMAGE_MAJOR = (("docker", "run", "--rm", "--entrypoint", "postgres", IMAGE, "--version"),
               (0, b"postgres (PostgreSQL) 19.2\n", b""))


def ps_ids(cid):
    return (("docker", "ps", "-q",
             "--filter", "label=com.docker.compose.project=proj",
             "--filter", "label=com.docker.compose.service=postgis"),
            (0, f"{cid}\n".encode() if cid else b"", b""))


def ps_writers(n=0):
    return (("docker", "ps", "-q",
             "--filter", "label=com.docker.compose.project=proj",
             "--filter", "label=com.docker.compose.service!=postgis"),
            (0, (("\n".join(f"w{i}" for i in range(n)) + "\n").encode() if n else b""), b""))


def psql(cid, database, sql_startswith, out, rc=0):
    return ((ANY, ANY, ANY, cid, "psql", "-U", "mrmap", "-d", database,
             "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", Prefix(sql_startswith)),
            (rc, out, b""))


TABLES = "public.django_content_type\npublic.registry_layer"
COUNTS_BEFORE = b"public.django_content_type\t3\npublic.registry_layer\t42\n"
EXT_OLD = b"plpgsql=1.0\npostgis=3.6.2\n"
EXT_NEW = b"plpgsql=1.0\npostgis=3.7.0\n"


def base_source_table(extra=()):
    """What a healthy OLD stack answers."""
    table = CONFIG_CALLS + [
        VOLUME_LS_OLD, INSPECT_OLD, INSPECT_NEW_ABSENT,
        PGVERSION_OLD, IMAGE_MAJOR,
        ps_ids(OLD_CID), ps_writers(0),
        psql(OLD_CID, "postgres", "SELECT datname FROM pg_database", f"{DB}\n".encode()),
        psql(OLD_CID, DB, "SELECT extname", EXT_OLD),
        psql(OLD_CID, DB, "SELECT schemaname", f"{TABLES}\n".encode()),
        psql(OLD_CID, DB, "SELECT 'public.django_content_type'", COUNTS_BEFORE),
        psql(OLD_CID, "postgres", "SHOW server_version", b"18.4\n"),
    ]
    table.extend(extra)
    return table


def base_target_table(extra=()):
    """What a healthy NEW stack (after restore) answers."""
    table = CONFIG_CALLS + [
        VOLUME_LS_OLD, INSPECT_OLD, INSPECT_NEW_ABSENT,
        PGVERSION_OLD, PGVERSION_NEW_EMPTY, IMAGE_MAJOR,
        # the entrypoint of a freshly started target pre-provisions all three
        psql(NEW_CID, "postgres", "SELECT 1 FROM pg_roles", b"1\n"),
        psql(NEW_CID, "postgres", "SELECT 1 FROM pg_database", b"1\n"),
        (("docker", "exec", "-i", NEW_CID, "dropdb", "-U", "mrmap", "--if-exists", DB),
         (0, b"", b"")),
        ps_ids(NEW_CID), ps_writers(0),
        psql(NEW_CID, "postgres", "SHOW server_version", b"19.2\n"),
        psql(NEW_CID, DB, "SELECT extname", EXT_NEW),
        psql(NEW_CID, DB, "SELECT schemaname", f"{TABLES}\n".encode()),
        psql(NEW_CID, DB, "SELECT 'public.django_content_type'", COUNTS_BEFORE),
        psql(NEW_CID, DB, "SELECT postgis_full_version", b"POSTGIS=3.7.0 GEOS=...\n"),
    ]
    table.extend(extra)
    return table


def run_phase(phase, stub, outdir=None, force=False, old_volume=None):
    """Invokes the tool exactly as __main__ would (top-level CannotRun included)."""
    upgrade = tool.Upgrade(tool.Runner(spawn=stub), project=None, outdir=outdir,
                           old_volume=old_volume, force=force)
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            rc = getattr(upgrade, phase)(log=buffer.write)
        except tool.CannotRun as exc:
            buffer.write(f"CANNOT  {exc}\n")
            rc = tool.EXIT_CANNOT
    return rc, buffer.getvalue(), upgrade


# ------------------------------------------------------------------ preflight

rc, out, up = run_phase("preflight", Stub(base_source_table()))
check("preflight green on 18 -> 19", rc == tool.EXIT_OK and "PostgreSQL 18" in out
      and "is 19" in out, out.strip()[:200])

rc, out, _ = run_phase("preflight", Stub(base_source_table(extra=[
    (volume_probe_key(OLD_VOL), (0, b"19\n", b""))])))
check("preflight refuses same major with the runbook pointer",
      rc == tool.EXIT_REFUSED and "update-postgis" in out, out.strip()[:200])

rc, out, _ = run_phase("preflight", Stub(base_source_table(extra=[
    (("docker", "run", "--rm", "--entrypoint", "postgres", IMAGE, "--version"),
     (0, b"postgres (PostgreSQL) 18.4\n", b"")),
    (volume_probe_key(OLD_VOL), (0, b"19\n", b""))])))
check("preflight refuses a downgrade", rc == tool.EXIT_REFUSED and "downgrade" in out,
      out.strip()[:200])

rc, out, _ = run_phase("preflight", Stub(base_source_table(extra=[
    psql(OLD_CID, DB, "SELECT extname", b"address_standardizer=3.6.2\npostgis=3.6.2\n")])))
check("preflight refuses an installed dropped extension",
      rc == tool.EXIT_REFUSED and "address_standardizer" in out
      and "runbook" in out.lower(), out.strip()[:200])

rc, out, _ = run_phase("preflight", Stub(CONFIG_CALLS + [
    (("docker", "compose", "config", "--format", "json"), (1, b"", b"DB_USER is unset"))],
    default=(1, b"", b"boom")))
check("preflight exits 2 when compose cannot resolve the deployment",
      rc == tool.EXIT_CANNOT and "DB_USER" in out, out.strip()[:200])

rc, out, _ = run_phase("preflight", Stub(base_source_table(extra=[ps_ids(None)])))
check("preflight passes without a running stack but says so",
      rc == tool.EXIT_OK and "OLD stack" in out, out.strip()[:200])

# The postgres images keep the cluster in different places per distribution:
# the volume root (plain alpine), data/ (debian) and $PG_MAJOR/docker (the
# postgis image this repository deploys). One probe must answer for all of
# them, and only a number counts as a cluster (issue #2326).
stub = Stub(base_source_table())
rc, out, _ = run_phase("preflight", stub)
probes = [a[-1] for a in stub.calls
          if a[:5] == ["docker", "run", "--rm", "--entrypoint", "sh"]]
check("the volume probe covers every known cluster layout",
      rc == tool.EXIT_OK and len(probes) == 1
      and all(p in probes[0] for p in
              ("/pgsrc/PG_VERSION", "/pgsrc/data/PG_VERSION",
               "/pgsrc/*/PG_VERSION", "/pgsrc/*/docker/PG_VERSION")),
      " | ".join(probes)[:200])

rc, out, _ = run_phase("preflight", Stub(base_source_table(extra=[
    (volume_probe_key(OLD_VOL), (0, b"garbage\n", b""))])))
check("preflight refuses a source whose marker is not a number",
      rc == tool.EXIT_CANNOT and "PG_VERSION" in out, out.strip()[:200])

# ---------------------------------------------------------------------- backup

with tempfile.TemporaryDirectory() as tmp:
    outdir = str(Path(tmp) / "run")
    rc, out, _ = run_phase("backup", Stub(base_source_table(extra=[
        (("docker", "exec", "-i", OLD_CID, "pg_dumpall", "-U", "mrmap", "--globals-only"),
         (0, b"CREATE ROLE mrmap;\nALTER ROLE mrmap WITH SUPERUSER;\n", b"")),
        (("docker", "exec", "-i", OLD_CID, "pg_dump", "-U", "mrmap", "-Fc", DB),
         (0, b"DUMPBYTES", b"")),
    ])), outdir=outdir)
    directory = Path(outdir)
    check("backup exits 0", rc == tool.EXIT_OK, out.strip()[:200])
    check("backup writes globals, dump and manifest",
          (directory / "globals.sql").is_file()
          and (directory / f"db-{DB}.dump").is_file()
          and (directory / "manifest.json").is_file())
    manifest = json.loads((directory / "manifest.json").read_text())
    check("manifest records the exact pre-upgrade side",
          manifest["source_major"] == 18
          and manifest["databases"][DB]["row_counts"] == {
              "public.django_content_type": 3, "public.registry_layer": 42}
          and manifest["databases"][DB]["extensions"] == ["plpgsql=1.0", "postgis=3.6.2"],
          json.dumps(manifest)[:200])
    check("manifest digests match the bytes on disk",
          manifest["files"][f"db-{DB}.dump"]["sha256"]
          == hashlib.sha256((directory / f"db-{DB}.dump").read_bytes()).hexdigest())

    stub = Stub(base_source_table(extra=[
        (("docker", "exec", "-i", OLD_CID, "pg_dumpall", "-U", "mrmap", "--globals-only"),
         (0, b"CREATE ROLE mrmap;\nALTER ROLE mrmap WITH SUPERUSER;\n", b"")),
        (("docker", "exec", "-i", OLD_CID, "pg_dump", "-U", "mrmap", "-Fc", DB),
         (0, b"DUMPBYTES", b"")),
    ]))
    run_phase("backup", stub, outdir=outdir)
    def call_index(needle):
        return next((i for i, a in enumerate(stub.calls) if needle in a), -1)
    globals_i = call_index("pg_dumpall")
    dump_i = call_index("pg_dump")
    counts_i = next((i for i, a in enumerate(stub.calls)
                     if "-c" in a and str(a[-1]).startswith("SELECT 'public.django_content_type'")), -1)
    check("backup takes globals before the dump before the row counts",
          0 <= globals_i < dump_i < counts_i,
          " | ".join(" ".join(a) for a in stub.calls)[:250] + f" misses={stub.misses[:4]}")

    rc, out, _ = run_phase("backup", Stub(base_source_table(extra=[ps_ids(None)])),
                           outdir=outdir)
    check("backup exits 2 without a running source", rc == tool.EXIT_CANNOT
          and "not running" in out, out.strip()[:200])

    rc, out, _ = run_phase("backup", Stub(base_source_table(extra=[
        psql(OLD_CID, "postgres", "SHOW server_version", b"19.2\n")])), outdir=outdir)
    check("backup refuses when the live server is not the source major",
          rc == tool.EXIT_REFUSED or (rc == tool.EXIT_CANNOT and "source major" in out),
          out.strip()[:200])

    rc, out, _ = run_phase("backup", Stub(base_source_table(extra=[
        (("docker", "volume", "ls", "--format", "{{.Name}}",
          "--filter", "label=com.docker.compose.project=proj"),
         (0, f"{OLD_VOL}\nproj_db-data-17\n".encode(), b""))])), outdir=outdir)
    check("backup exits 2 over two candidate volumes naming both",
          rc == tool.EXIT_CANNOT and "db-data-17" in out and OLD_VOL in out,
          out.strip()[:200])

# --------------------------------------------------------------------- restore

with tempfile.TemporaryDirectory() as tmp:
    outdir = str(Path(tmp) / "run")
    # a completed backup to restore from, over both dump databases
    run_phase("backup", Stub(base_source_table(extra=[
        psql(OLD_CID, "postgres", "SELECT datname FROM pg_database",
             f"{DB}\npostgres\n".encode()),
        (("docker", "exec", "-i", OLD_CID, "pg_dumpall", "-U", "mrmap", "--globals-only"),
         (0, b"CREATE ROLE mrmap;\nALTER ROLE mrmap WITH SUPERUSER;\n", b"")),
        (("docker", "exec", "-i", OLD_CID, "pg_dump", "-U", "mrmap", "-Fc", DB),
         (0, b"DUMPBYTES", b"")),
    ])), outdir=outdir)

    rc, out, _ = run_phase("restore", Stub(base_target_table()), outdir=str(Path(tmp) / "none"))
    check("restore exits 2 without a manifest", rc == tool.EXIT_CANNOT
          and "--dir" in out, out.strip()[:200])

    restore_extras = [
        (("docker", "compose", "-p", "proj", "up", "-d", "--build", "--wait", "postgis"),
         (0, b"", b"")),
        (("docker", "exec", "-i", NEW_CID, "psql", "-U", "mrmap", "-d", "postgres",
          "-v", "ON_ERROR_STOP=1", "-f", "-"), (0, b"", b"")),
        (("docker", "exec", "-i", NEW_CID, "createdb", "-U", "mrmap", DB), (0, b"", b"")),
        (("docker", "exec", "-i", NEW_CID, "pg_restore", "-U", "mrmap", "-d", ANY),
         (0, b"", b"")),
    ]
    stub = Stub(base_target_table(extra=restore_extras))
    rc, out, _ = run_phase("restore", stub, outdir=outdir)
    check("restore exits 0 on the happy path", rc == tool.EXIT_OK,
          out.strip()[:300] + f" misses={stub.misses[:6]}")
    joined = [" ".join(a) for a in stub.calls]
    def first_index(contains):
        return next((i for i, a in enumerate(stub.calls) if contains(a)), -1)
    up_i = first_index(lambda a: "up" in a and "--wait" in a)
    globals_i = first_index(lambda a: "psql" in a and "-f" in a and a[-1] == "-")
    dropdb_i = first_index(lambda a: "dropdb" in a)
    createdb_i = first_index(lambda a: "createdb" in a)
    restore_i = first_index(lambda a: "pg_restore" in a)
    check("restore builds the target via the compose healthcheck, then globals, "
          "dropdb, createdb and pg_restore in that order",
          up_i >= 0 and "--build" in stub.calls[up_i] and "--wait" in stub.calls[up_i]
          and up_i < globals_i < dropdb_i < createdb_i < restore_i,
          " | ".join(joined[:8])[:250])
    check("restore never names the source volume: it only ever writes the target",
          all(OLD_VOL not in " ".join(a) for a in stub.calls),
          " | ".join(joined)[:250])

    # the target's entrypoint provisioned this cluster: pre-created role and
    # POSTGRES_DB must not break the import nor survive it (issue #2328)
    imports = [i for (a, i) in stub.inputs if "-f" in a and a[-1] == "-"]
    check("globals import omits the entrypoint's own CREATE ROLE and keeps ALTER ROLE",
          len(imports) == 1 and imports[0] is not None
          and b"CREATE ROLE mrmap;" not in imports[0]
          and b"ALTER ROLE mrmap" in imports[0], repr(imports)[:200])
    dropped = [a[-1] for a in stub.calls if "dropdb" in a]
    check("restore recreates the application database but never the maintenance one",
          dropped == [DB] and [a[-1] for a in stub.calls if "createdb" in a] == [DB],
          " | ".join(" ".join(a) for a in stub.calls if "dropdb" in a)[:200])

    stub_plain = Stub(base_target_table(extra=restore_extras + [
        psql(NEW_CID, "postgres", "SELECT 1 FROM pg_roles", b"")]))
    run_phase("restore", stub_plain, outdir=outdir)
    plain_imports = [i for (a, i) in stub_plain.inputs if "-f" in a and a[-1] == "-"]
    check("globals import keeps CREATE ROLE when the target does not pre-create the role",
          len(plain_imports) == 1 and plain_imports[0] is not None
          and b"CREATE ROLE mrmap;" in plain_imports[0], repr(plain_imports)[:200])

    rc, out, _ = run_phase("restore", Stub(base_target_table(extra=[
        PGVERSION_NEW_FILLED,
    ])), outdir=outdir)
    check("restore refuses a non-empty target without --force",
          rc == tool.EXIT_REFUSED and "already carries" in out, out.strip()[:200])

    rc, out, _ = run_phase("restore", Stub(base_target_table(extra=[
        (volume_probe_key(NEW_VOL), (0, b"garbage\n", b"")),
    ])), outdir=outdir)
    check("restore refuses a target whose marker is not a number",
          rc == tool.EXIT_REFUSED and "already carries" in out, out.strip()[:200])

    rc, out, _ = run_phase("restore", Stub(base_target_table(extra=[ps_writers(2)])),
                           outdir=outdir)
    check("restore refuses while application writers run",
          rc == tool.EXIT_REFUSED and "application container" in out, out.strip()[:200])

    tampered = Path(outdir) / f"db-{DB}.dump"
    original = tampered.read_bytes()
    tampered.write_bytes(b"TAMPERED")
    rc, out, _ = run_phase("restore", Stub(base_target_table(extra=[
        (("docker", "compose", "-p", "proj", "up", "-d", "--build", "--wait", "postgis"),
         (0, b"", b"")),
    ])), outdir=outdir)
    check("restore refuses a dump whose bytes no longer match the manifest",
          rc == tool.EXIT_REFUSED and "digest" in out, out.strip()[:200])
    tampered.write_bytes(original)

# ---------------------------------------------------------------------- verify

with tempfile.TemporaryDirectory() as tmp:
    outdir = str(Path(tmp) / "run")
    run_phase("backup", Stub(base_source_table(extra=[
        (("docker", "exec", "-i", OLD_CID, "pg_dumpall", "-U", "mrmap", "--globals-only"),
         (0, b"CREATE ROLE mrmap;\nALTER ROLE mrmap WITH SUPERUSER;\n", b"")),
        (("docker", "exec", "-i", OLD_CID, "pg_dump", "-U", "mrmap", "-Fc", DB),
         (0, b"DUMPBYTES", b"")),
    ])), outdir=outdir)

    rc, out, _ = run_phase("verify", Stub(base_target_table()), outdir=outdir)
    check("verify exits 0 when every table matches", rc == tool.EXIT_OK, out.strip()[:250])
    evidence_path = Path(outdir) / "evidence.json"
    report_path = Path(outdir) / "EVIDENCE.md"
    evidence = json.loads(evidence_path.read_text())
    check("verify writes the evidence report the release review asked for",
          evidence_path.is_file() and report_path.is_file()
          and evidence["target"]["major"] == 19
          and evidence["findings"] == []
          and "postgis_full_version" in evidence["target"]["databases"][DB],
          json.dumps(evidence)[:200])

    rc, out, _ = run_phase("verify", Stub(base_target_table(extra=[
        psql(NEW_CID, DB, "SELECT 'public.django_content_type'",
             b"public.django_content_type\t41\npublic.registry_layer\t42\n")])),
        outdir=outdir)
    check("verify fails a row-count drift naming the table",
          rc == tool.EXIT_REFUSED and "public.django_content_type" in out
          and "3 rows before, 41 after" in out, out.strip()[:250])

    rc, out, _ = run_phase("verify", Stub(base_target_table(extra=[
        psql(NEW_CID, DB, "SELECT schemaname", b"public.registry_layer\n")])),
        outdir=outdir)
    check("verify fails a missing table", rc == tool.EXIT_REFUSED and "is gone" in out,
          out.strip()[:200])

    rc, out, _ = run_phase("verify", Stub(base_target_table(extra=[
        psql(NEW_CID, DB, "SELECT extname", b"plpgsql=1.0\npostgis=3.6.2\n")])),
        outdir=outdir)
    check("verify tolerates the expected extension version drift 3.6 -> 3.7",
          rc == tool.EXIT_OK, out.strip()[:200])

# --------------------------------------------------------------- rollback/safety

rc, out, _ = run_phase("rollback_plan", Stub(base_source_table()))
check("rollback-plan prints the way back without executing it",
      rc == tool.EXIT_OK and "stop postgis" in out and OLD_VOL in out
      and "up -d postgis" in out, out.strip()[:250])

for bad in (["docker", "volume", "rm", "proj_db-data-18"],
            ["docker", "container", "rm", "abc"],
            ["docker", "system", "prune", "-f"],
            ["docker", "compose", "-p", "proj", "down", "-v"]):
    try:
        tool.assert_safe(bad)
        check(f"assert_safe blocks {' '.join(bad)}", False)
    except AssertionError:
        check(f"assert_safe blocks {' '.join(bad)}", True)

rc, out, up_preflight = run_phase("preflight", Stub(base_source_table()))
rc2, out2, up_rollback = run_phase("rollback_plan", Stub(base_source_table()))
swept = " ".join(" ".join(a) for a in up_preflight.runner.calls + up_rollback.runner.calls)
check("recorded commands of the read-only phases carry no destructive docker verb",
      not any(word in swept for word in ("volume rm", "container rm", "system prune", "down")))

# ----------------------------------------------------------------------- wiring

compose_text = (ROOT / "docker-compose.yml").read_text()
check("the compose migration guide points at the script",
      "pg_major_upgrade.py" in compose_text
      and "migration guide" in compose_text, "compose comment still hand-copy-only")

runbook_text = (ROOT / "docs" / "source" / "administration"
                / "release-operator-runbook.rst").read_text()
check("the runbook hands the cross-major move to the script",
      "pg_major_upgrade.py" in runbook_text)

reference_text = (ROOT / "docs" / "agent-reference" / "root.md").read_text()
check("the agent reference lists the script and its offline suite",
      "scripts/pg_major_upgrade.py" in reference_text
      and "test_pg_major_upgrade.py" in reference_text)

check("the module documents its exit-code contract",
      "Exit 0" in (SCRIPTS / "pg_major_upgrade.py").read_text())

# ----------------------------------------------------------------------- report

failed = [name for name, ok, _ in RESULTS if not ok]
for name, ok, detail in RESULTS:
    if not ok:
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))
print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
sys.exit(1 if failed or len(RESULTS) < 25 else 0)

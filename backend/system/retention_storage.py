"""Read the storage an operator has to decide about, without deciding anything (#1500).

#1497 binds this deployment to one rule: bound the growth of PostgreSQL and
media storage *without* taking back active work, provenance, audit evidence or
anything an alert or a recovery still needs. A policy which deletes is only half
of that promise; the other half is that a person can see what a deletion is
about to cost. This module is the reading half of #1500 and nothing else:
estimated **and** measured table, index and TOAST sizes, row counts which may
stay estimated, and the bytes and inodes below the media root — each either a
value with its evidence class, or a named reason why nothing was answered.

Why a module of its own, when the sibling capacity readers of
:mod:`system.capacity_measures` and the system status view already query the
database: those answer *this deployment's throughput and liveness*. Neither
reads a size or an inode, and the status view answers only one total database
size for the admin screen — no per table breakdown, no index/TOAST split, no
estimated row count, no media bytes, and above all no per-dataset view. Those
are exactly what distinguishes "the disk grew" from "this policy is what grew
it", which is the statement the operator needs before opting a destructive
policy in. So this module reads the catalog the framework already exposes
(Django's model metadata for the table names, PostgreSQL's own catalog for the
sizes) instead of growing a status endpoint into a second measurement engine.

Four rules bind a change here:

*   **Read only, and provably so.** No statement in this module writes, and the
    whole report runs in a read-only transaction with a statement timeout, so a
    blocked or pathological read cannot stall the deployment it inspects. It
    dispatches no task, takes no lock beyond its own transaction and opens no
    file for writing. :func:`inspect_storage` is what a dry run is allowed to
    call.
*   **Bounded, never exhaustive.** Sizes come from the catalog, which answers in
    one lookup per table; a row count is measured only under an explicit cap,
    and a scan of the media tree stops at a node budget and says so. Nothing
    here pays a full-table ``count()`` by default, and nothing here walks a
    column or a foreign key.
*   **Estimated is not measured, and unknown is not zero.** Every number is a
    :class:`Quantity` with a state — measured, estimated or unavailable — plus
    the reason for the latter two. A table ``reltuples`` of ``-1`` (never
    analyzed) answers an estimated zero *with that reason attached*, and a
    missing directory answers unavailable. The vocabulary is deliberately the
    same shape epic #1324 established for the capacity readings: a reader can
    never present a guess as this deployment's measurement.
*   **No paths, no credentials.** The report names model metadata, table names,
    settings keys and storage backend classes — never a filesystem path, a URL
    or anything that smells like a credential. Sizes are bytes; the text
    rendering formats them afterwards.

The deletion half of #1500 deliberately does not exist here. Estimating what a
cleanup *would* take back is #1499's job, because eligibility — the age bound,
the per-scope cap, the protected floor and every domain guard — lives with the
owning manager (#1397) and the policy registry, and a CLI which guessed at
eligibility would be a second source of truth for it. :func:`policy_preview` is
the single seam where those numbers arrive once the registry lands, and the
preview of a policy which has no such selector yet says so instead of inventing
one.
"""

import inspect
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import connection, transaction
from django.db.utils import DatabaseError, OperationalError, ProgrammingError

#: the state vocabulary of epic #1324: a value, an estimate with a stated
#: basis, or no answer with a named reason. ``None`` and ``0`` are different
#: statements, so neither is ever a stand-in for the other
STATE_MEASURED = "measured"
STATE_ESTIMATED = "estimated"
STATE_UNAVAILABLE = "unavailable"
STATES = (STATE_MEASURED, STATE_ESTIMATED, STATE_UNAVAILABLE)

#: why a read stayed unanswered; a new reason has to be added here, so a report
#: can never carry a typo the machine-readable consumer cannot switch on
REASON_NOT_POSTGRESQL = "not_postgresql"
REASON_QUERY_FAILED = "query_failed"
REASON_TABLE_ABSENT = "table_absent"
REASON_NO_STATISTICS = "no_statistics"
REASON_COUNT_BUDGET_DECLINED = "count_budget_declined"
REASON_NO_TIME_COLUMN = "no_time_column"
REASON_NO_CUTOFF = "no_cutoff"
REASON_UNSUPPORTED_STORAGE = "storage_without_filesystem_location"
REASON_DIRECTORY_ABSENT = "directory_absent"
REASON_DIRECTORY_UNREADABLE = "directory_unreadable"
REASON_SCAN_BUDGET_EXHAUSTED = "scan_budget_exhausted"
REASON_SELECTOR_MISSING = "no_domain_selector"
REASON_POLICY_UNKNOWN = "unknown_policy"

#: one statement_timeout for every catalog read of one report, in ms. The
#: catalog answers in milliseconds on a healthy deployment; the timeout is the
#: guard against a report which meets a lock or a huge TOAST lookup, not a
#: budget an operator tunes
STATEMENT_TIMEOUT_MS = 60_000

#: how deep below the media root a scan descends. MrMap stores below one
#: prefix per model, so two levels cover the layout a deployment actually has;
#: a deeper tree reports the budget it hit rather than following it
MEDIA_TREE_DEPTH = 2

#: nodes one media scan may visit before it stops and says so. It is a bound on
#: the *inspection*, not on the data: a report which hits it is still correct,
#: it just answers the totals it could reach and flags the scan as incomplete
MEDIA_SCAN_NODE_BUDGET = 100_000

#: the row count of a dataset is estimated by default, and only measured when
#: the caller names a cap. This is that cap's ceiling: a count above it is not
#: answered rather than answered slowly
MAX_MEASURED_ROWS = 1_000_000

#: settings whose value is the lifetime of something, in days. Each entry names
#: a knob a policy of #1497's provisional proposal would read, so an operator
#: can see the deployment's current lifetime answers next to the sizes they
#: belong to, and a ``0`` (eligible as soon as it closed) stays visibly
#: different from a missing key (no bound configured)
LIFETIME_SETTINGS = (
    "SLOW_REQUEST_DUMP_RETENTION_DAYS",
    "SLOW_REQUEST_DUMP_MAX_FILES",
    "MONITORING_PROBE_RESPONSE_RETENTION_DAYS",
    "BACKGROUND_PROCESS_RETENTION_DAYS",
    "OPERATIONAL_INCIDENT_RETENTION_DAYS",
    "HARVEST_TEMP_FILE_RETENTION_DAYS",
    "HARVEST_TEMP_FILE_CLEANUP_RETENTION_DAYS",
    "CAPACITY_TELEMETRY_RETENTION_DAYS",
    "RETENTION_CLEANUP_INTERVAL_MINUTES",
    "RETENTION_CLEANUP_ENABLED",
)


class RetentionStorageError(Exception):
    """A request this reader refuses to answer, as an error to report."""


@dataclass(frozen=True)
class Quantity:
    """One number, with the evidence class it deserves.

    Attributes:
        state (str): one of :data:`STATES`.
        value (int|float|None): the reading; ``None`` whenever the state is
            ``unavailable``, and never a zero standing in for no answer.
        reason (str|None): why the state is what it is — the reason of an
            unavailable read, or the basis of an estimated one.
        details (dict): bounded, non-sensitive context (a table name, a
            settings key, the budget which stopped a scan).
    """

    state: str = STATE_MEASURED
    value: None | int | float = None
    reason: str | None = None
    details: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.state not in STATES:
            raise RetentionStorageError(f"unknown state {self.state!r}")
        if self.state == STATE_UNAVAILABLE and self.value is not None:
            raise RetentionStorageError(
                "an unavailable reading carries no value, it carries a reason")

    @property
    def is_answer(self):
        """Whether a number may be presented at all."""
        return self.state != STATE_UNAVAILABLE

    def as_dict(self):
        """The machine-readable shape: state and reason always present.

        A consumer switching on ``state`` never has to guess whether a missing
        key means zero or means no answer, which is the confusion this whole
        module exists to prevent.
        """
        return {"state": self.state, "value": self.value, "reason": self.reason,
                "details": dict(self.details)}

    @classmethod
    def measured(cls, value, **details):
        return cls(STATE_MEASURED, value, None, dict(details))

    @classmethod
    def estimated(cls, value, reason, **details):
        return cls(STATE_ESTIMATED, value, reason, dict(details))

    @classmethod
    def unavailable(cls, reason, **details):
        return cls(STATE_UNAVAILABLE, None, reason, dict(details))


def is_postgresql():
    """Whether the size catalog this module reads is the one being read."""
    return connection.vendor == "postgresql"


def as_utc(moment):
    """The same instant in UTC, so a report compares two clocks honestly."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=dt_timezone.utc)
    return moment.astimezone(dt_timezone.utc)


# ---------------------------------------------------------------------------
# the catalog reads
# ---------------------------------------------------------------------------

def _cursor():
    return connection.cursor()


def _quoted(identifier):
    """A quoted SQL identifier from Django's own quoting — never an f-string.

    The table comes from a model's ``_meta.db_table`` and the column from a
    field the model really has, so both are already framework-controlled; they
    still enter the statement through the driver's quoting rather than as text,
    so the read stays parameter-shaped even for an identifier an integration
    supplies.
    """
    return connection.ops.quote_name(identifier)


def _set_statement_timeout(cursor):
    """Bound this report's own reads; see :data:`STATEMENT_TIMEOUT_MS`.

    Through ``set_config`` rather than ``SET LOCAL statement_timeout = %s``:
    a ``SET`` value is not a bind parameter in PostgreSQL, so the statement
    form reaches the server as ``SET … = $1`` and answers a syntax error —
    which, caught as a failed read, would silently cost every size reading in
    the report. ``set_config(…, true)`` is the same transaction-local setting
    and does take its value as a parameter.
    """
    cursor.execute(
        "select pg_catalog.set_config('statement_timeout', %s, true)",
        (str(int(STATEMENT_TIMEOUT_MS)),))


def table_exists(cursor, table_name):
    """Whether the connected database has a table of that name.

    On PostgreSQL this is one catalog lookup; elsewhere Django's own
    introspection answers, so "the table is not there" stays a real finding on
    any engine rather than collapsing into a failed query.
    """
    if not is_postgresql():
        return table_name in connection.introspection.table_names()
    cursor.execute(
        "select 1 from pg_catalog.pg_class c"
        " join pg_catalog.pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = current_schema() and c.relname = %s"
        " and c.relkind in ('r', 'p') limit 1", (table_name,))
    return cursor.fetchone() is not None


def catalog_sizes(cursor, table_name):
    """Heap, index and TOAST bytes of one table, plus its estimated row count.

    ``pg_total_relation_size`` is heap plus every index plus TOAST — the number
    an operator sees reflected in the disk — while the three parts answer
    *where* it went: a history table whose heap is small and whose TOAST is
    enormous is a document problem, not a row problem. ``reltuples`` is the
    planner's estimate and is labelled as such; ``-1`` means the table was
    never analyzed, which is reported as a reason instead of being silently
    turned into zero rows.

    Args:
        cursor (psycopg.Cursor): the report's own read-only cursor
        table_name (str): the physical table name, from model metadata

    Returns:
        dict | None: the catalog row, or ``None`` when no such table exists or
            the connected engine has no such catalog
    """
    if not is_postgresql():
        return None
    cursor.execute(
        "select pg_catalog.pg_total_relation_size(c.oid) as total_bytes,"
        " pg_catalog.pg_table_size(c.oid) as heap_bytes,"
        " pg_catalog.pg_indexes_size(c.oid) as index_bytes,"
        " coalesce(pg_catalog.pg_total_relation_size("
        " nullif(c.reltoastrelid, 0)), 0)"
        " as toast_bytes,"
        " coalesce(nullif(c.reltuples::real, -1)::bigint, 0) as estimated_rows,"
        " c.reltuples < 0 as never_analyzed,"
        " coalesce(s.last_autovacuum, s.last_vacuum) as last_vacuum,"
        " coalesce(s.last_autoanalyze, s.last_analyze) as last_analyze"
        " from pg_catalog.pg_class c"
        " join pg_catalog.pg_namespace n on n.oid = c.relnamespace"
        " left join pg_catalog.pg_stat_user_tables s on s.relid = c.oid"
        " where n.nspname = current_schema() and c.relname = %s"
        " and c.relkind in ('r', 'p')", (table_name,))
    return _row_as_dict(cursor)


def _row_as_dict(cursor):
    row = cursor.fetchone()
    if row is None:
        return None
    return {column[0]: value for column, value in zip(cursor.description, row)}


def index_sizes(cursor, table_name, limit=20):
    """The largest indexes of one table, by name and bytes.

    Bounded by ``limit`` on purpose: the question is "which index dominates",
    not "enumerate the schema", and an unbounded list would make the report's
    own size grow with the schema it inspects.
    """
    if not is_postgresql():
        return []
    cursor.execute(
        "select c.relname as index_name,"
        " pg_catalog.pg_relation_size(c.oid) as index_bytes"
        " from pg_catalog.pg_index i"
        " join pg_catalog.pg_class t on t.oid = i.indrelid"
        " join pg_catalog.pg_namespace tn on tn.oid = t.relnamespace"
        " join pg_catalog.pg_class c on c.oid = i.indexrelid"
        " where tn.nspname = current_schema() and t.relname = %s"
        " order by pg_catalog.pg_relation_size(c.oid) desc limit %s",
        (table_name, int(limit)))
    return _rows_as_dicts(cursor)


def _rows_as_dicts(cursor):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def database_size():
    """The total size of the connected database, or an unavailable read."""
    if not is_postgresql():
        return Quantity.unavailable(REASON_NOT_POSTGRESQL)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select pg_catalog.pg_database_size(current_database())")
            return Quantity.measured(cursor.fetchone()[0])
    except (DatabaseError, OperationalError, ProgrammingError) as exc:
        return Quantity.unavailable(REASON_QUERY_FAILED, error=type(exc).__name__)


def database_size_estimate():
    """The sum of the schemas this deployment owns, as the estimate of its total.

    An estimate belongs beside the measurement, not instead of it: comparing
    the two answers whether space is still held by dead tuples and by indexes
    PostgreSQL has not reclaimed — the difference between "the policy deleted"
    and "the disk is smaller", which #1497 explicitly refuses to conflate.
    """
    if not is_postgresql():
        return Quantity.unavailable(REASON_NOT_POSTGRESQL)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select coalesce(sum(pg_catalog.pg_total_relation_size("
                " c.oid)), 0) from pg_catalog.pg_class c"
                " join pg_catalog.pg_namespace n on n.oid = c.relnamespace"
                " where n.nspname = current_schema()"
                " and c.relkind in ('r', 'p')")
            return Quantity.measured(cursor.fetchone()[0])
    except (DatabaseError, OperationalError, ProgrammingError) as exc:
        return Quantity.unavailable(REASON_QUERY_FAILED, error=type(exc).__name__)


def measure_rows(table_name, max_rows=MAX_MEASURED_ROWS, time_column=None,
                 until=None):
    """Count one table, but only within a budget the caller named.

    Without ``max_rows`` the answer stays an estimate: a ``count(*)`` on a
    table of tens of millions of rows is the expensive query a routine
    inspection must not pay, and the planner already knows the order of
    magnitude. With a budget, the count runs as ``limit n + 1`` so "exactly at
    the budget" and "over the budget" are distinguishable, and over the budget
    answers no value rather than a slow one.

    Args:
        table_name (str): the physical table name, from model metadata
        max_rows (int|None): measure only up to this many rows; ``None`` keeps
            the estimate
        time_column (str|None): count only rows older than ``until`` in this
            column, for a preview of an age bound
        until (datetime|None): the cutoff of the age bound

    Returns:
        Quantity: measured, or estimated from ``reltuples``, or unavailable
    """
    if time_column is not None and not _is_identifier(time_column):
        raise RetentionStorageError(
            f"time column {time_column!r} is not a plain column name")
    try:
        with connection.cursor() as cursor:
            if not table_exists(cursor, table_name):
                return Quantity.unavailable(
                    REASON_TABLE_ABSENT, table=table_name)
            if max_rows is None:
                catalog = catalog_sizes(cursor, table_name)
                return _estimated_rows(table_name, catalog)
            where, params = "", []
            if time_column is not None:
                if until is None:
                    raise RetentionStorageError(
                        "a time column needs the cutoff it counts against")
                where = " where {} < %s".format(_quoted(time_column))
                params = [as_utc(until)]
            bounded = ('select count(*) from (select 1 from {}{} limit %s)'
                       " as bounded").format(_quoted(table_name), where)
            cursor.execute(bounded, (*params, int(max_rows) + 1))
            counted = cursor.fetchone()[0]
            if counted > max_rows:
                return Quantity.unavailable(
                    REASON_COUNT_BUDGET_DECLINED, table=table_name,
                    budget=int(max_rows))
            return Quantity.measured(counted, table=table_name,
                                     budget=int(max_rows))
    except (DatabaseError, OperationalError, ProgrammingError) as exc:
        return Quantity.unavailable(REASON_QUERY_FAILED, table=table_name,
                                    error=type(exc).__name__)


def _estimated_rows(table_name, catalog):
    """The planner's row estimate, labelled with why it is only an estimate.

    No catalog, no estimate: an engine without ``reltuples`` answers an unknown
    here rather than an estimate borrowed from somewhere else.
    """
    if not catalog and not is_postgresql():
        return Quantity.unavailable(REASON_NOT_POSTGRESQL, table=table_name)
    if not catalog:
        return Quantity.unavailable(REASON_TABLE_ABSENT, table=table_name)
    if catalog.get("never_analyzed"):
        return Quantity.estimated(
            0, REASON_NO_STATISTICS, table=table_name,
            hint="run ANALYZE or wait for autovacuum")
    return Quantity.estimated(
        int(catalog.get("estimated_rows") or 0), "reltuples",
        table=table_name)


def _is_identifier(name):
    """Whether a name is safe to quote into a statement at all.

    Table and column names here come from Django's own model metadata, never
    from a CLI argument — but a caller that reads a name from a file still
    cannot steer a statement with it.
    """
    return bool(name) and all(
        char.isalnum() or char == "_" for char in name)


# ---------------------------------------------------------------------------
# the media tree
# ---------------------------------------------------------------------------

def storage_location(name=None):
    """The filesystem location of a storage backend, or ``None``.

    Only a filesystem storage can be measured in bytes and inodes. A remote or
    object storage answers ``None`` and the report names it as a scope this
    inspection does not cover — a scope covered is a scope reported, and
    guessing at a prefix would present a number as the deployment's media
    footprint when it is somebody else's object store.
    """
    from django.core.files.storage import storages

    key = name or "default"
    try:
        storage = storages[key]
    except Exception:
        return None
    return getattr(storage, "location", None)


def scan_media(location=None, node_budget=MEDIA_SCAN_NODE_BUDGET,
               prefixes=None, sample_limit=3, max_entries_per_prefix=10):
    """Bytes and inodes below the media root, within a node budget.

    A scan walks at most :data:`MEDIA_TREE_DEPTH` levels so the cost belongs to
    the inspection and not to how many files a deployment accumulated: below
    that depth everything is totalled as one entry per directory and the
    report flags the scan as incomplete rather than pretending the total is
    complete. Sizes come from ``stat``; an inode count is a *file* count
    (``st_blocks`` would report allocation, which a filesystem may share or
    compress, and is not what an operator reasons about).

    Args:
        location (str|None): directory to scan; defaults to ``MEDIA_ROOT``
        node_budget (int): nodes to visit before stopping
        prefixes (list[str]|None): restrict to these subdirectories of the root
        sample_limit (int): how many of the largest subdirectories to name

    Returns:
        dict: totals as :class:`Quantity` objects plus scan bounds; no path
    """
    root = location if location is not None else getattr(
        settings, "MEDIA_ROOT", None)
    if not root:
        return _media_unavailable(REASON_UNSUPPORTED_STORAGE)
    if not os.path.isdir(root):
        return _media_unavailable(REASON_DIRECTORY_ABSENT)
    if not os.access(root, os.R_OK | os.X_OK):
        return _media_unavailable(REASON_DIRECTORY_UNREADABLE)

    # no prefixes means the root itself; a None prefix would be a bug in the
    # caller, so it is never joined
    targets = [root] if not prefixes else [
        os.path.join(root, prefix) for prefix in prefixes]
    total_bytes = 0
    total_files = 0
    largest = []
    visited = 0
    budget_hit = False
    walked_any = False
    for target in targets:
        if not os.path.isdir(target):
            continue
        # an existing directory answers zero, which is a measurement; only a
        # scan which reached no directory at all answers no number
        walked_any = True
        walked = _walk_tree(target, node_budget - visited)
        if walked is None:
            budget_hit = True
            break
        visited += walked["nodes"]
        total_bytes += walked["bytes"]
        total_files += walked["files"]
        largest.append({"name": os.path.basename(target) or "(root)",
                        "bytes": walked["bytes"], "files": walked["files"]})
        largest.sort(key=lambda entry: -entry["bytes"])
        largest = largest[:max(0, int(sample_limit))]

    if not walked_any:
        report = _media_unavailable(REASON_DIRECTORY_ABSENT)
        report["visited_nodes"] = visited
        report["node_budget"] = int(node_budget)
        if budget_hit:
            report["scan_reason"] = REASON_SCAN_BUDGET_EXHAUSTED
        return report
    report = {
        "bytes": Quantity.measured(total_bytes, budget=int(node_budget),
                                   nodes=visited),
        "files": Quantity.measured(total_files, nodes=visited),
        "directories": Quantity.measured(len(largest)),
        "largest": largest[:max(0, int(max_entries_per_prefix))],
        "visited_nodes": visited,
        "node_budget": int(node_budget),
        "depth": MEDIA_TREE_DEPTH,
        "complete": not budget_hit,
    }
    if budget_hit:
        report["scan_reason"] = REASON_SCAN_BUDGET_EXHAUSTED
    return report


def _serialize_media(scan):
    """The scan's readings as JSON, keeping its scan bounds as they are.

    The reader hands out :class:`Quantity` objects and the report hands out
    dicts: one conversion point, so a consumer of the JSON never meets a
    Python object where a state/value/reason object belongs.
    """
    serialized = dict(scan)
    for key in ("bytes", "files", "directories"):
        quantity = scan.get(key)
        serialized[key] = (quantity.as_dict()
                           if isinstance(quantity, Quantity) else quantity)
    return serialized


def _media_unavailable(reason):
    """The shape of :func:`scan_media` when nothing could be read."""
    return {
        "bytes": Quantity.unavailable(reason),
        "files": Quantity.unavailable(reason),
        "directories": Quantity.unavailable(reason),
        "largest": [],
        "visited_nodes": 0,
        "node_budget": 0,
        "depth": MEDIA_TREE_DEPTH,
        "complete": False,
        "scan_reason": reason,
    }


def _walk_entries(entries, total, stack, depth, node_budget, visited):
    """Account for one directory's entries; ``None`` when the budget ran out.

    A directory at the last counted depth is totalled by :func:`_total_leaf`
    instead of joining the walk, a file adds its own bytes; the new number of
    visited nodes comes back so the caller owns the budget's bookkeeping.
    """
    for entry in entries:
        visited += 1
        if node_budget is not None and visited > node_budget:
            return None
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if depth + 1 >= MEDIA_TREE_DEPTH:
                    leaf = _total_leaf(entry)
                    total["bytes"] += leaf["bytes"]
                    total["files"] += leaf["files"]
                else:
                    stack.append((entry.path, depth + 1))
            elif entry.is_file(follow_symlinks=False):
                total["bytes"] += entry.stat(follow_symlinks=False).st_size
                total["files"] += 1
        except OSError:
            continue
    return visited


def _walk_tree(root, node_budget):
    """Total one directory, one level at a time; ``None`` when the budget ran out.

    Depth is counted from ``root``, and the entries below
    :data:`MEDIA_TREE_DEPTH` are totalled in one ``scandir`` per directory
    without recursing into them — which is both the bound and the reason a
    large media tree costs this reader milliseconds, not minutes.
    """
    if node_budget is not None and node_budget <= 0:
        return None
    total = {"bytes": 0, "files": 0, "nodes": 1}
    stack = [(root, 0)]
    visited = 1
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        visited = _walk_entries(entries, total, stack, depth, node_budget,
                                visited)
        if visited is None:
            return None
    total["nodes"] = visited
    return total


def _total_leaf(directory):
    """Bytes and files of a subtree, without recursing further down."""
    total = {"bytes": 0, "files": 0}
    pending = [directory.path]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    total["bytes"] += entry.stat(follow_symlinks=False).st_size
                    total["files"] += 1
            except OSError:
                continue
    return total


def lifetime_settings():
    """The deployment's current lifetime answers, key by key, as declared.

    A missing key answers ``None`` — "no bound configured" — and is never
    filled in with this module's own default: #1497 distinguishes
    ``enabled=false``, a null age (unbounded) and a zero age (immediate after
    eligibility), and a report which guessed at a default would blur exactly
    that.
    """
    answers = {}
    for key in LIFETIME_SETTINGS:
        answers[key] = getattr(settings, key, None)
    return answers


# ---------------------------------------------------------------------------
# the report
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DatasetSpec:
    """What an operator wants the size of, named by model metadata only.

    Attributes:
        id (str): stable key of the dataset in the report.
        app_label (str), model_name (str): resolved through Django's own
            metadata, so a renamed table changes the reading by changing the
            model rather than by editing a table name here.
        time_field (str|None): the column an age bound would read; ``None``
            says "this dataset has no single usable timestamp" and no count
            against a cutoff is offered for it.
        media_prefixes (list[str]|None): subdirectories of ``MEDIA_ROOT`` which
            belong to this dataset, when it owns files at all.
    """

    id: str
    app_label: str
    model_name: str
    time_field: None | str = None
    media_prefixes: None | tuple = None

    def table_name(self):
        """The physical table, from the model — the only place that knows it."""
        from django.apps import apps

        try:
            model = apps.get_model(self.app_label, self.model_name)
        except LookupError as exc:
            raise RetentionStorageError(
                f"dataset {self.id} names {self.app_label}.{self.model_name}"
                " which does not resolve") from exc
        return model._meta.db_table

    def declared_time_field(self):
        """The time column, but only if the model really has it.

        A declaration which drifted from the model answers ``None`` — reported
        as :data:`REASON_NO_TIME_COLUMN` — instead of failing the report or
        silently reading another column.
        """
        from django.apps import apps
        from django.core.exceptions import FieldDoesNotExist

        if not self.time_field:
            return None
        try:
            model = apps.get_model(self.app_label, self.model_name)
            model._meta.get_field(self.time_field)
        except (LookupError, FieldDoesNotExist):
            return None
        return self.time_field


def _media_scope(report, datasets, location, node_budget, extra_media_prefixes):
    """Scan the media root into the report and name what it could not answer.

    A ``None`` location is answered here rather than passed on: a storage
    without a filesystem location has no bytes to total, and letting
    :func:`scan_media` fall back to ``MEDIA_ROOT`` would report somebody
    else's tree as the deployment's media footprint.
    """
    if location is None:
        report["media"] = _serialize_media(
            _media_unavailable(REASON_UNSUPPORTED_STORAGE))
        report["unknowns"].append({
            "what": "media", "reason": REASON_UNSUPPORTED_STORAGE})
        return
    prefixes = list(_media_prefixes(datasets) or ())
    prefixes += [p for p in (extra_media_prefixes or ()) if p not in prefixes]
    report["media"] = _serialize_media(scan_media(
        location=location, node_budget=node_budget, prefixes=prefixes or None))
    if report["media"].get("scan_reason"):
        report["unknowns"].append({
            "what": "media", "reason": report["media"]["scan_reason"]})


def _catalog_scope(report, datasets, include_counts, cutoff, index_limit,
                   max_rows):
    """Read the size catalog for every dataset, in one read-only transaction."""
    try:
        with transaction.atomic(using=connection.alias):
            cursor = _cursor()
            if is_postgresql():
                _set_statement_timeout(cursor)
                cursor.execute("SET LOCAL transaction_read_only = on")
            for dataset in datasets:
                entry = _inspect_dataset(
                    cursor, dataset, include_counts=include_counts,
                    cutoff=cutoff, index_limit=index_limit,
                    max_rows=max_rows)
                report["datasets"].append(entry)
                _tally_coverage(report, entry)
    except (DatabaseError, OperationalError, ProgrammingError) as exc:
        report["warnings"].append(
            f"the catalog read failed ({type(exc).__name__}); the report "
            "answers its totals and the media scan only")
        report["unknowns"].append({
            "what": "catalog", "reason": REASON_QUERY_FAILED,
            "error": type(exc).__name__})


def inspect_storage(datasets=(), include_counts=False, cutoff=None,
                    media=True, node_budget=MEDIA_SCAN_NODE_BUDGET,
                    index_limit=20, extra_media_prefixes=(),
                    max_rows=MAX_MEASURED_ROWS):
    """The whole read-only inspection, as one report.

    One transaction, read-only, with a statement timeout — so a report which
    meets a lock answers what it can and marks the rest unavailable instead of
    hanging the deployment. A single failing read degrades its own dataset and
    the run still answers: a partial report plus a non-zero exit status is more
    useful to an operator than no report at all, and the exit status is the
    CLI's decision, not this function's.

    Args:
        datasets (list[DatasetSpec]): the datasets to read; empty answers only
            the storage-level totals
        include_counts (bool): measure row counts within
            :data:`MAX_MEASURED_ROWS` instead of estimating them
        cutoff (datetime|None): the instant an age bound would decide against,
            echoed into the report so a preview can be reproduced
        media (bool): scan the media root
        node_budget (int): the bound of that scan
        index_limit (int): how many indexes per table to name

    Returns:
        dict: the report; every number a :class:`Quantity` as dict, every
            non-answer with a reason
    """
    report = {
        "generated_at": datetime.now(dt_timezone.utc).isoformat(),
        "cutoff": as_utc(cutoff).isoformat() if cutoff else None,
        "engine": {"vendor": connection.vendor,
                   "read_only": True,
                   "statement_timeout_ms": STATEMENT_TIMEOUT_MS},
        "scope": {"requested": [dataset.id for dataset in datasets],
                  "media": bool(media),
                  "media_prefixes": sorted(
                      set(_media_prefixes(datasets) or ())
                      | set(extra_media_prefixes or ()))},
        "coverage": {"measured": [], "estimated": [], "unavailable": []},
        "totals": {
            "database_bytes": database_size().as_dict(),
            "schema_estimate_bytes": database_size_estimate().as_dict(),
        },
        "datasets": [],
        "unknowns": [],
        "warnings": [],
    }
    if not is_postgresql():
        report["warnings"].append(
            f"the connected engine is {connection.vendor}, whose size catalog "
            "this reader does not read; every size reading is unavailable")

    if datasets:
        _catalog_scope(report, datasets, include_counts, cutoff, index_limit,
                       max_rows)

    if media:
        _media_scope(report, datasets, storage_location(), node_budget,
                     extra_media_prefixes)
    else:
        report["media"] = _serialize_media(_media_unavailable("not_requested"))

    report["lifetime_settings"] = lifetime_settings()
    if is_postgresql():
        report["growth"] = _growth_note(report)
    return report


def _media_prefixes(datasets):
    prefixes = []
    for dataset in datasets:
        for prefix in (dataset.media_prefixes or ()):
            if prefix not in prefixes:
                prefixes.append(prefix)
    return prefixes or None


def _inspect_dataset(cursor, dataset, include_counts, cutoff, index_limit,
                     max_rows=MAX_MEASURED_ROWS):
    """One dataset's sizes, rows and file totals, or the reasons it has none."""
    entry = {"id": dataset.id, "app_label": dataset.app_label,
             "model_name": dataset.model_name}
    try:
        table = dataset.table_name()
    except RetentionStorageError as exc:
        return _no_table_entry(entry, detail=str(exc))
    entry["table"] = table
    if not table_exists(cursor, table):
        return _no_table_entry(entry)

    catalog = catalog_sizes(cursor, table) or {}
    _catalog_quantities(entry, catalog, table, include_counts, max_rows,
                        index_limit, cursor)
    _cutoff_quantity(entry, dataset, table, cutoff, include_counts, max_rows)
    _dataset_media(entry, dataset)
    return entry


def _no_table_entry(entry, detail=None):
    """The entry of a dataset whose table this reader cannot reach.

    A table which cannot even be named (``detail`` set) has no size at all; a
    table which is simply not in the schema has neither size nor rows — the
    two shapes stay distinguishable in the report.
    """
    unknown = {"what": "table", "reason": REASON_TABLE_ABSENT}
    if detail is not None:
        entry["table"] = None
        unknown["detail"] = detail
        entry["total_bytes"] = Quantity.unavailable(REASON_TABLE_ABSENT).as_dict()
    else:
        for key in ("total_bytes", "heap_bytes", "index_bytes", "toast_bytes"):
            entry[key] = Quantity.unavailable(REASON_TABLE_ABSENT).as_dict()
        entry["rows"] = Quantity.unavailable(REASON_TABLE_ABSENT).as_dict()
    entry["unknowns"] = [unknown]
    return entry


def _catalog_quantities(entry, catalog, table, include_counts, max_rows,
                        index_limit, cursor):
    """Sizes, row estimate, largest indexes and maintenance stamps of one table."""
    for key in ("total_bytes", "heap_bytes", "index_bytes", "toast_bytes"):
        entry[key] = _size_quantity(catalog.get(key), table).as_dict()
    entry["rows"] = (
        (measure_rows(table, max_rows=max_rows) if include_counts
         else _estimated_rows(table, catalog)).as_dict())
    entry["indexes"] = [
        {"name": row["index_name"],
         "bytes": _index_quantity(row["index_bytes"], table).as_dict()}
        for row in index_sizes(cursor, table, limit=index_limit)]
    maintenance = {}
    for key in ("last_vacuum", "last_analyze"):
        value = catalog.get(key)
        maintenance[key] = as_utc(value).isoformat() if value else None
    entry["maintenance"] = maintenance
    if catalog.get("never_analyzed"):
        _add_unknown(entry, "rows", REASON_NO_STATISTICS)


def _cutoff_quantity(entry, dataset, table, cutoff, include_counts, max_rows):
    """Rows older than the cutoff — or the reason the question has no answer."""
    time_field = dataset.declared_time_field()
    entry["time_field"] = time_field
    if time_field is None:
        entry["rows_before_cutoff"] = Quantity.unavailable(
            REASON_NO_TIME_COLUMN).as_dict()
    elif cutoff is None:
        entry["rows_before_cutoff"] = Quantity.unavailable(
            REASON_NO_CUTOFF, table=table).as_dict()
    else:
        entry["rows_before_cutoff"] = measure_rows(
            table, max_rows=max_rows if include_counts else None,
            time_column=time_field, until=cutoff).as_dict()


def _dataset_media(entry, dataset):
    """The file totals below the prefixes this dataset declared, if any."""
    if not dataset.media_prefixes:
        return
    report = scan_media(prefixes=list(dataset.media_prefixes))
    entry["media"] = {
        "bytes": report["bytes"].as_dict(),
        "files": report["files"].as_dict(),
        "complete": report["complete"],
    }
    if report.get("scan_reason"):
        _add_unknown(entry, "media", report["scan_reason"])


def _add_unknown(entry, what, reason):
    entry["unknowns"] = entry.get("unknowns", [])
    entry["unknowns"].append({"what": what, "reason": reason})


def _size_quantity(value, table):
    """A catalog byte reading, or the reason this engine has none."""
    if value is None:
        reason = (REASON_NOT_POSTGRESQL if not is_postgresql()
                  else REASON_QUERY_FAILED)
        return Quantity.unavailable(reason, table=table)
    return Quantity.measured(int(value), table=table)


def _index_quantity(value, table):
    if value is None:
        return Quantity.unavailable(REASON_QUERY_FAILED, table=table)
    return Quantity.measured(int(value), table=table)


def _tally_coverage(report, entry):
    """Which datasets this report could actually answer, by evidence class."""
    states = []
    for key in ("total_bytes", "rows"):
        quantity = entry.get(key) or {}
        states.append(quantity.get("state", STATE_UNAVAILABLE))
    if STATE_MEASURED in states:
        report["coverage"]["measured"].append(entry["id"])
    elif STATE_ESTIMATED in states:
        report["coverage"]["estimated"].append(entry["id"])
    else:
        report["coverage"]["unavailable"].append(entry["id"])


def _growth_note(report):
    """Where the bytes are, as the reader's own observation.

    A rough ranking and the gap between the measured database and the sum of
    its tables. It says nothing about *why* — a growing table is not yet a
    policy which may delete from it — and it is stated as a note, because the
    baseline an operator keeps is a pair of these reports, not this sentence.
    """
    rows = []
    for entry in report["datasets"]:
        total = entry.get("total_bytes") or {}
        if total.get("state") == STATE_MEASURED:
            rows.append({"id": entry["id"], "bytes": total["value"]})
    rows.sort(key=lambda row: -row["bytes"])
    note = {"largest": rows[:10]}
    measured = report["totals"]["database_bytes"]
    estimate = report["totals"]["schema_estimate_bytes"]
    if measured["state"] == STATE_MEASURED and estimate["state"] == STATE_MEASURED:
        note["unaccounted_bytes"] = max(
            0, (measured["value"] or 0) - (estimate["value"] or 0))
        note["unaccounted_note"] = (
            "database total minus the sum of this schema's tables: indexes in "
            "other schemas, free space PostgreSQL has not returned to the "
            "operating system, and WAL. Deletion does not guarantee its "
            "reclamation (#1497)")
    return note


def policy_preview(registry=None, ids=None, cutoff=None,
                   enabled_only=False):
    """A read-only preview of policies, delegating every decision to the registry.

    This is the seam between #1500 and #1499, and it is deliberately thin: the
    preview lists what the registry says, echoes the cutoff a run would decide
    against, and reports what a policy would take back **only** by calling the
    selector the *policy itself* declares on the owning manager. It never
    selects rows on its own, so a preview cannot disagree with the executor
    about eligibility, and a policy which has no selector yet answers
    :data:`REASON_SELECTOR_MISSING` rather than a guess. It never deletes, never
    dispatches a task and never takes a lock.

    Args:
        registry (callable|None): ``registry() -> iterable`` of policies;
            defaults to :func:`_default_registry`
        ids (list[str]|None): the selected policy ids; ``None`` means all
        cutoff (datetime|None): the instant to preview against
        enabled_only (bool): restrict to enabled policies

    Returns:
        dict: one preview per requested policy, in the order they were asked
            for, plus the unknowns which stop a preview from being a number
    """
    policies, registry_failure = _load_policies(registry)
    by_id = {_policy_id(policy): policy for policy in policies}
    selected, unknown = _select_policies(by_id, ids, enabled_only)
    preview = {
        "cutoff": as_utc(cutoff).isoformat() if cutoff else None,
        "policies": [],
        "unknowns": [{"what": policy_id, "reason": REASON_POLICY_UNKNOWN}
                     for policy_id in unknown],
    }
    if registry_failure:
        preview["unknowns"].append({"what": "registry",
                                    "reason": REASON_QUERY_FAILED,
                                    "error": registry_failure})
    for policy in selected:
        preview["policies"].append(_preview_policy(policy, cutoff))
    return preview


def _load_policies(registry):
    """The policies to preview, and the reason there are none if there are none.

    A registry which raises is foreign code too: the inspection answers an
    empty list plus a named unknown rather than crashing on it.
    """
    try:
        return list(registry() if registry is not None
                    else _default_registry()), None
    except Exception as exc:
        return [], type(exc).__name__


def _default_registry():
    """The registry of #1499, if this deployment already has one.

    Imported lazily and probed by name, so the inspection of #1500 works on a
    checkout where #1499 has not landed yet, and works unchanged after it has:
    there is exactly one registry, and this reader follows it rather than
    shadowing it.
    """
    try:
        module = __import__("system.retention_policies", fromlist=["*"])
    except ImportError:
        return ()
    for name in ("enabled_policies", "all_policies", "policies"):
        getter = getattr(module, name, None)
        if callable(getter):
            return getter()
    return ()


def _select_policies(by_id, ids, enabled_only):
    if ids is None:
        policies = list(by_id.values())
        if enabled_only:
            policies = [p for p in policies if getattr(p, "is_enabled", False)]
        return policies, []
    selected, unknown = [], []
    for policy_id in ids:
        policy = by_id.get(policy_id)
        if policy is None:
            unknown.append(policy_id)
            continue
        if enabled_only and not getattr(policy, "is_enabled", False):
            unknown.append(policy_id)
            continue
        selected.append(policy)
    return selected, unknown


def _policy_id(policy):
    """The policy's own key, however #1499 chose to spell it.

    Read by attribute probe rather than fixed, so the seam does not have to
    change on the day the registry lands: this module has no opinion about the
    registry's field names, only about not inventing its own.
    """
    for name in ("policy_id", "id", "key"):
        value = getattr(policy, name, None)
        if value:
            return str(value)
    return repr(policy)


def _preview_policy(policy, cutoff):
    entry = {
        "id": _policy_id(policy),
        "enabled": bool(getattr(policy, "is_enabled", False)),
        "app_label": getattr(policy, "app_label", None),
        "model_name": getattr(policy, "model_name", None),
        "bounds": {
            "max_age_days": getattr(policy, "max_age_days", None),
            "max_per_scope": getattr(policy, "max_per_scope", None),
            "min_per_scope": getattr(policy, "min_per_scope", None),
            "batch_size": getattr(policy, "batch_size", None),
            "max_rows_per_run": getattr(policy, "max_rows_per_run", None),
            "max_seconds_per_run": getattr(policy, "max_seconds_per_run", None),
        },
        "deletion_estimate": Quantity.unavailable(
            REASON_SELECTOR_MISSING).as_dict(),
    }
    selector = _policy_selector(policy)
    if selector is None or not _accepts_preview(selector):
        # a selector which cannot be told "preview only" is not a preview
        # selector, so the preview refuses to call it rather than risk being
        # the one thing which deletes
        return entry
    try:
        rows = selector(cutoff=cutoff, preview=True)
    except Exception as exc:
        # the selector is foreign domain code (#1397); whatever it complains
        # about, one policy's answer must not take the whole preview down with
        # it, and the type of the complaint is what an operator needs
        entry["deletion_estimate"] = Quantity.unavailable(
            REASON_QUERY_FAILED, error=type(exc).__name__).as_dict()
        return entry
    entry["deletion_estimate"] = _as_quantity(rows).as_dict()
    return entry


def _accepts_preview(selector):
    """Whether a selector can be asked for a preview, by its own signature.

    Checked before the call rather than by catching what the call raises: a
    selector is domain code, and a preview which discovered it had called a
    deleting method by reading the row count afterwards would be no preview at
    all.
    """
    try:
        parameters = inspect.signature(selector).parameters
    except (TypeError, ValueError):
        return False
    preview = parameters.get("preview")
    if preview is not None and preview.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY):
        return True
    return any(parameter.kind is inspect.Parameter.VAR_KEYWORD
               for parameter in parameters.values())


def _policy_selector(policy):
    """The owning manager's preview selector, if the policy declares one.

    The name is read from the policy rather than guessed from the model, so the
    domain — not this module — decides what a preview of its own data means and
    keeps that code with its own tests (#1397).
    """
    from django.apps import apps

    name = getattr(policy, "selector_method", None)
    if not name:
        return None
    try:
        model = apps.get_model(policy.app_label, policy.model_name)
    except LookupError:
        return None
    manager = getattr(model, "objects", None)
    method = getattr(manager, name, None)
    return method if callable(method) else None


def _as_quantity(rows):
    if isinstance(rows, Quantity):
        return rows
    if isinstance(rows, int):
        return Quantity.estimated(
            rows, "domain_selector",
            note="rows the owning manager says are eligible; bytes are never "
                 "guessed (#1497)")
    if isinstance(rows, dict) and "rows" in rows:
        quantity = Quantity.estimated(
            int(rows["rows"]), "domain_selector")
        return quantity
    return Quantity.unavailable(REASON_SELECTOR_MISSING)


def format_bytes(value):
    """Bytes as a human string; ``None`` and a non-answer stay visible as such."""
    if value is None:
        return "unknown"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024.0 or unit == "TiB":
            return f"{size:3.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:3.1f} TiB"

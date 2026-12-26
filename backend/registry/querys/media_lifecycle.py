"""The storage referenced by rows, as domain reads (#1501).

This module is the read side of the media lifecycle: which prefixes of the
media storage belong to which model field, whether a stored name may ever be
deleted, whether a name is still referenced — by a current row **or** by a
historical row whose owning record still stands — and whether a stored
document is actually missing or the storage merely refused to answer. The
durable deletion intent, the claim and the flush live in
``system.media_lifecycle``; what belongs here per #1397 is the *selection*:
knowing which stored names no row answers for anymore, and telling that apart
from a storage which cannot be asked.

Three rules bound every read below:

*   **mtime is a hold, never a verdict.** A recently written file is held as a
    possible in-flight writer; an old mtime is not evidence of an orphan. The
    orphan evidence is always a row fact: no current row names the file and no
    historical row with a living owner names it either.
*   **a refusal is not an absence.** ``storage.exists()`` answering with an
    exception is reported as a refusal and kept distinct from the file being
    gone; nothing downstream may collapse the two — the difference is the
    difference between damaged metadata and a damaged storage.
*   **only declared namespaces are walkable and deletable.** The inventory
    below is the allowlist: a name which does not sit inside a deletable
    namespace of this list is never a candidate, whatever it looks like. Path
    traversal, absolute paths and backslashes are rejected before any storage
    call, so no read or delete here can leave its namespace.

Namespaces which other machinery owns — the harvest temporaries of
#1237/#1263/#1295 — and live credential material (``ext_auth_keys``) are
inventoried for *reference resolution and reporting* but marked
non-deletable: this tool reports about them and never removes from them.
"""

import posixpath
import re
from dataclasses import dataclass, field

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db.models.fields.files import FileField

#: the three answers a storage probe may give; ``PROBE_ERROR`` is deliberately
#: its own answer and never collapsed into ``ABSENT`` (#1501)
PRESENT = "present"
ABSENT = "absent"
PROBE_ERROR = "probe_error"

#: the two answers a deletion attempt may add
DELETED = "deleted"
REFUSED = "refused"


class MediaInventoryError(Exception):
    """The inventory does not answer what was asked of it (fail closed)."""


@dataclass(frozen=True)
class MediaNamespace:
    """One inventoried subtree of the media storage and its owning field.

    ``app_label`` plus ``field_name`` name where the references live; the
    ``prefix`` is what a stored name must start with to belong here at all,
    which is also what disambiguates two fields of the same name (the
    ``extented_description`` of a harvesting log is not the one of a
    background process log). ``deletable`` is the allowlist decision: a
    non-deletable namespace is inventoried so its files are recognised as
    references and reported when missing, and never so they could be taken.
    """

    id: str
    label: str
    app_label: str
    field_name: str
    prefix: str
    name_pattern: str
    deletable: bool
    note: str


#: the allowlist, one entry per subtree; ``docs/source/development/
#: retention-storage-inventory.md`` names where each prefix is written.
MEDIA_NAMESPACES = (
    MediaNamespace(
        id="xml_documents",
        label="stored xml documents",
        app_label="registry",
        field_name="xml_backup_file",
        prefix="xml_documents/",
        name_pattern=r"^xml_documents/[^/]+/[^/]+$",
        deletable=True,
        note="the document rows (services, jobs, metadata records) and "
             "their history own these",
    ),
    MediaNamespace(
        id="harvesting_logs",
        label="harvesting log attachments",
        app_label="registry",
        field_name="extented_description",
        prefix="HarvestingLog/",
        name_pattern=r"^HarvestingLog/[^/]+/[^/]+$",
        deletable=True,
        note="rows of registry.HarvestingLog own these; the row sweep of "
             "#1499 registers the intent when such a row goes",
    ),
    MediaNamespace(
        id="background_process_logs",
        label="background process log attachments",
        app_label="notify",
        field_name="extented_description",
        prefix="BackgroundProcessLog/",
        name_pattern=r"^BackgroundProcessLog/[^/]+/[^/]+$",
        deletable=True,
        note="rows of notify.BackgroundProcessLog own these",
    ),
    MediaNamespace(
        id="probe_responses",
        label="stored probe responses",
        app_label="registry",
        field_name="response_body",
        prefix="probe_responses/",
        name_pattern=r"^probe_responses/[^/]+/\d+/response$",
        deletable=True,
        note="monitoring probe result rows own these",
    ),
    MediaNamespace(
        id="proxy_request_logs",
        label="security proxy request bodies",
        app_label="registry",
        field_name="body",
        prefix="security_proxy/logs/requests/",
        name_pattern=r"^security_proxy/logs/requests/[^/]+/[^/]+/[^/]+$",
        deletable=True,
        note="proxy request log rows own these; their model delete removes "
             "the body, a queryset delete does not — that is the gap of #1501",
    ),
    MediaNamespace(
        id="proxy_response_logs",
        label="security proxy response bodies",
        app_label="registry",
        field_name="content",
        prefix="security_proxy/logs/responses/",
        name_pattern=r"^security_proxy/logs/responses/[^/]+/[^/]+/[^/]+$",
        deletable=True,
        note="proxy response log rows own these; same bypass as the "
             "request bodies",
    ),
    MediaNamespace(
        id="preview_images",
        label="stored map context previews",
        app_label="registry",
        field_name="preview_image",
        prefix="preview_images/",
        name_pattern=r"^preview_images/[^/]+/[^/]+$",
        deletable=True,
        note="rows of the map context offerings own these",
    ),
    MediaNamespace(
        id="temporary_md_metadata_file",
        label="harvest temporaries",
        app_label="registry",
        field_name="md_metadata_file",
        prefix="temporary_md_metadata_file/",
        name_pattern=r"^temporary_md_metadata_file/.+$",
        deletable=False,
        note="owned by the harvest cleanup of #1237/#1263/#1295 — this "
             "tool reports here and never deletes",
    ),
    MediaNamespace(
        id="ext_auth_keys",
        label="external authentication keys",
        app_label="registry",
        field_name="key_file",
        prefix="ext_auth_keys/",
        name_pattern=r"^ext_auth_keys/.+$",
        deletable=False,
        note="live credential material — reported, never deleted",
    ),
    MediaNamespace(
        id="root_preview_images",
        label="legacy metadata previews",
        app_label="registry",
        field_name="preview_image",
        prefix=None,
        name_pattern=r"^[\w][\w.+-]*$",
        deletable=False,
        note="no namespace at all (MEDIA_ROOT root); inventoried so such "
             "names are recognised as references and reported when missing",
    ),
)

_PATTERNS = {ns.id: re.compile(ns.name_pattern) for ns in MEDIA_NAMESPACES}


# --------------------------------------------------------------------------
# the inventory itself
# --------------------------------------------------------------------------

def namespaces():
    """The inventory, as declared. Read-only."""
    return MEDIA_NAMESPACES


def deletable_namespaces(namespace_ids=None):
    """The deletable entries, optionally restricted to the given ids."""
    if namespace_ids is not None:
        known = {ns.id for ns in MEDIA_NAMESPACES}
        unknown = sorted(set(namespace_ids) - known)
        if unknown:
            raise MediaInventoryError(
                f"unknown media namespace(s): {', '.join(unknown)}")
    selected = [ns for ns in MEDIA_NAMESPACES if ns.deletable]
    if namespace_ids is None:
        return selected
    wanted = set(namespace_ids)
    return [ns for ns in selected if ns.id in wanted]


def _file_field(model, field_name):
    """The model's ``FileField`` of that name, or None."""
    try:
        file_field = model._meta.get_field(field_name)
    except FieldDoesNotExist:
        return None
    return file_field if isinstance(file_field, FileField) else None


def models_for(app_label, field_name):
    """The concrete models of the app whose table stores that file column.

    Field ownership decides, not inheritance spelling: for a multi-table
    hierarchy the parent table holds the column and its manager sees every
    descendant row, so the parent alone is returned; for a purely abstract
    chain each concrete model holds its own copy and all of them are.
    """
    holders = {}
    for model in apps.get_models():
        if model._meta.app_label != app_label:
            continue
        file_field = _file_field(model, field_name)
        if file_field is None:
            continue
        holder = file_field.model
        if holder._meta.abstract:
            holder = model
        if holder._meta.concrete_model is holder:
            holders[holder._meta.label] = holder
    return list(holders.values())


def storage_models(namespace):
    """The concrete models which store a namespace's file column."""
    return models_for(namespace.app_label, namespace.field_name)


def storage_class_path(storage):
    """The dotted path of a storage's class — the ledger's audit identity.

    Computed here once so the intent and the flush describe the same storage
    with the same string; the flush refuses to act when the current default
    storage no longer answers to what the ledger recorded.
    """
    return f"{type(storage).__module__}.{type(storage).__name__}"


def validate_inventory():
    """The inventory's problems as a list, empty when it still names real fields.

    A renamed or removed field must stop the tool rather than let it walk a
    namespace nobody owns anymore — fail closed, like the registry validation
    of #1499 does for its selection methods.
    """
    problems = []
    for ns in MEDIA_NAMESPACES:
        if ns.deletable and not storage_models(ns):
            problems.append(
                f"namespace {ns.id}: no concrete model of app "
                f"{ns.app_label} has a FileField {ns.field_name}")
    return problems


def deletable_fields_for_model(model):
    """The (namespace, field name) pairs of ``model`` whose files may go.

    The hook of the #1499 row sweep asks this before it deletes: these are
    the columns whose values must become deletion intents in the same
    transaction as the row. A column only qualifies when the model is one the
    inventory resolves for the namespace (or a subclass of such a holder), so
    a same-named column elsewhere cannot route files into the allowlist.
    """
    pairs = []
    for ns in MEDIA_NAMESPACES:
        if not ns.deletable or model._meta.app_label != ns.app_label:
            continue
        if _file_field(model, ns.field_name) is None:
            continue
        if not any(holder is model or issubclass(model, holder)
                   or issubclass(holder, model)
                   for holder in storage_models(ns)):
            continue
        pairs.append((ns, ns.field_name))
    return pairs


# --------------------------------------------------------------------------
# names
# --------------------------------------------------------------------------

_ABSOLUTE = re.compile(r"^([a-zA-Z]:[\\/]|/)")
_DRIVE = re.compile(r"^[a-zA-Z]:")


def validate_name(name):
    """``None`` when ``name`` is a syntactically safe relative storage name.

    Rejects the shapes a path could hide in — absolute paths, drive letters,
    backslashes, NUL, empty or non-normalised segments, and any ``.``/``..``
    segment — before any storage is asked. This is what makes the allowlist
    unescapable.

    Returns:
        str|None: the refusal reason, or None when the name is well-formed.
    """
    if not name:
        return "empty storage name"
    if "\x00" in name:
        return "NUL in storage name"
    if "\\" in name:
        return "backslash in storage name"
    if _ABSOLUTE.match(name) or _DRIVE.match(name):
        return "absolute storage name"
    segments = name.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        return "traversal or empty segment in storage name"
    if posixpath.normpath(name) != name:
        return "non-normalised storage name"
    return None


def validate_deletable_name(name):
    """``None`` when the name may be deleted; the refusal reason otherwise.

    Well-formed *and* inside a deletable namespace whose pattern it matches —
    a name in a reported-only namespace (harvest temporaries, credential
    keys, the MEDIA_ROOT root) is refused even when it reached the ledger.
    """
    reason = validate_name(name)
    if reason is not None:
        return reason
    for ns in MEDIA_NAMESPACES:
        if ns.deletable and _PATTERNS[ns.id].match(name):
            return None
    return "not in a deletable namespace"


def namespace_for_name(name):
    """The inventory entry a stored name belongs to, or None.

    The allowlist question in one place: a name which is not well-formed has
    no namespace at all — it is not "in some namespace with a bad path" — and
    a name outside every declared prefix belongs to nothing this tool knows.
    """
    if validate_name(name) is not None:
        return None
    # declared order is the priority: a deletable namespace is asked before
    # the reported-only ones, so preview_images/ wins over the MEDIA_ROOT root
    for ns in MEDIA_NAMESPACES:
        if _PATTERNS[ns.id].match(name):
            return ns
    return None


# --------------------------------------------------------------------------
# reference resolution
# --------------------------------------------------------------------------

def _history_model_of(model):
    """The simple-history model of ``model``, or None when untracked.

    simple_history records the manager name it bound on the tracked model's
    ``_meta`` (``simple_history_manager_attribute``); the generated history
    model itself carries no back reference to the tracked model.
    """
    manager_name = getattr(
        model._meta, "simple_history_manager_attribute", None)
    if not manager_name:
        return None
    historical = getattr(model, manager_name).model
    return historical if hasattr(historical, "history_type") else None


def _reference_field_pairs():
    """The distinct (app_label, field_name) columns references may live in."""
    seen = {}
    for ns in MEDIA_NAMESPACES:
        seen.setdefault((ns.app_label, ns.field_name), None)
    return list(seen)


def _historical_referrers(model, column, name, max_reference_names):
    """Historical rows naming ``name`` whose owner row still stands.

    Args:
        model (type): the concrete model whose history is asked.
        column (dict): the file column filter naming the storage name.
        name (str): the exact storage name to look for.
        max_reference_names (int|None): cap on the owner candidates; when
            exceeded the call fails closed with :class:`MediaInventoryError`.

    Returns:
        list: ``Reference`` rows for the living historical owners.
    """
    historical = _history_model_of(model)
    if historical is None:
        return []
    pk_attr = model._meta.pk.attname
    candidates = list(historical.objects.filter(
        **column).values_list(pk_attr, flat=True))
    if max_reference_names is not None \
            and len(candidates) > max_reference_names:
        raise MediaInventoryError(
            f"{historical._meta.label} names {name} in more rows "
            "than the cap — refusing to answer unreferenced")
    if not candidates:
        return []
    alive = set(model._default_manager.filter(
        **{f"{pk_attr}__in": candidates}
    ).values_list(pk_attr, flat=True))
    return [Reference(f"{model._meta.label}#{owner_pk}", True)
            for owner_pk in sorted((c for c in candidates if c in alive),
                                   key=str)]


def find_references(name, *, max_reference_names=None):
    """Every row which still answers the stored name ``name``.

    Current rows of any inventoried column always bind; historical rows bind
    while their owning record still stands — the audit trail of a live record
    needs the document file its history names, while the historical row of a
    record which aged out is no claim on storage anymore (the row family is
    the very thing the #1499 sweep took, and its sweep registers the intent
    for exactly that moment).

    Args:
        name (str): the exact storage name to look for.
        max_reference_names (int|None): cap on the historical owner candidates
            per table; when exceeded the call fails closed with
            :class:`MediaInventoryError` instead of answering "not referenced".

    Returns:
        References: the current owners and the historical owners whose base
        row still exists.
    """
    references = References()
    for app_label, field_name in _reference_field_pairs():
        for model in models_for(app_label, field_name):
            column = {field_name: name}
            for pk in model._default_manager.filter(
                    **column).values_list("pk", flat=True):
                references.current.append(
                    Reference(f"{model._meta.label}#{pk}", False))
            references.history_alive.extend(_historical_referrers(
                model, column, name, max_reference_names))
    return references


def _collect_current_names(model, field_name, current, max_reference_names):
    """Adds the names one model's inventoried column currently holds.

    The bound is the *global* set, not this model's contribution: exceeding
    it fails closed rather than answering from a truncated set.
    """
    names = model._default_manager.exclude(
        **{field_name: ""}).exclude(
        **{field_name: None}).values_list(field_name, flat=True)
    for name in names.iterator():
        if len(current) >= max_reference_names:
            raise MediaInventoryError(
                f"more than {max_reference_names} referenced names — "
                "raise the cap, never run a sweep on a truncated set")
        current.add(name)


def _collect_protected_names(model, field_name, protected,
                             max_reference_names):
    """Adds the historical names of ``model``'s still-living owner rows.

    Only the historical names of living owners protect; the big historical
    table is asked exclusively inside that bounded set. The same global-bound
    rule as :func:`_collect_current_names` applies.
    """
    historical = _history_model_of(model)
    if historical is None:
        return
    pk_attr = model._meta.pk.attname
    alive = set(model._default_manager.values_list(
        pk_attr, flat=True))
    if len(alive) >= max_reference_names:
        raise MediaInventoryError(
            f"more than {max_reference_names} owner rows in "
            f"{model._meta.label} — raise the cap")
    if not alive:
        return
    names = historical.objects.filter(
        **{f"{pk_attr}__in": list(alive)}).exclude(
        **{field_name: ""}).exclude(
        **{field_name: None}).values_list(field_name, flat=True)
    for name in names.iterator():
        if len(protected) >= max_reference_names:
            raise MediaInventoryError(
                f"more than {max_reference_names} history-protected "
                "names — raise the cap, never run a sweep on a "
                "truncated set")
        protected.add(name)


def referenced_name_sets(*, max_reference_names):
    """The sets of names inventoried columns still hold, in one pass each.

    Discovery asks this once per fire instead of querying per candidate.
    ``max_reference_names`` bounds the memory the sets may take; exceeding it
    fails closed, because answering "unreferenced" from a truncated set would
    delete live files.

    Returns:
        tuple: ``(current_names, history_protected_names)`` — the second holds
        only names whose historical row's owner still stands.
    """
    current, protected = set(), set()
    for app_label, field_name in _reference_field_pairs():
        for model in models_for(app_label, field_name):
            _collect_current_names(
                model, field_name, current, max_reference_names)
            _collect_protected_names(
                model, field_name, protected, max_reference_names)
    return current, protected


def history_orphan_names(namespace, current_names, *, max_reference_names):
    """Names a historical row still names whose owner row is gone.

    These are the files orphaned by a row deletion which did not register an
    intent — the bypass of #1501 (queryset deletes, cascades, deletions made
    before the ledger existed). The missing owner is the orphan evidence; the
    caller still applies the grace before anything goes.
    """
    orphans = set()
    for model in storage_models(namespace):
        historical = _history_model_of(model)
        if historical is None:
            continue
        pk_attr = model._meta.pk.attname
        alive = set(model._default_manager.values_list(pk_attr, flat=True))
        if len(alive) >= max_reference_names:
            raise MediaInventoryError(
                f"more than {max_reference_names} owner rows in "
                f"{model._meta.label} — raise the cap")
        rows = historical.objects.exclude(
            **{namespace.field_name: ""}).exclude(
            **{namespace.field_name: None}).values_list(
            pk_attr, namespace.field_name)
        for owner_pk, name in rows.iterator():
            if owner_pk in alive or name in current_names:
                continue
            orphans.add(name)
    return orphans


@dataclass(frozen=True)
class Reference:
    """One row which answers a stored name."""

    label: str
    historical: bool

    def __str__(self):
        return f"{self.label} (history)" if self.historical else self.label


@dataclass
class References:
    """What still needs a stored name, split by how binding the answer is."""

    current: list = field(default_factory=list)
    history_alive: list = field(default_factory=list)

    @property
    def referenced(self):
        """Whether any row a live deployment can show still names the file."""
        return bool(self.current or self.history_alive)

    def describe(self):
        """The owners as printable strings — for the report, never for logic."""
        return [str(ref) for ref in (*self.current, *self.history_alive)]


# --------------------------------------------------------------------------
# storage probes — refusal is never absence
# --------------------------------------------------------------------------

def probe(storage, name):
    """Ask the storage whether ``name`` is there.

    Returns:
        tuple: ``(status, error)`` with status in ``PRESENT``, ``ABSENT`` or
        ``PROBE_ERROR``. An exception from the storage is a refusal to answer
        — the caller must treat the file as *unknown*, never as missing.
    """
    try:
        return (PRESENT, None) if storage.exists(name) else (ABSENT, None)
    except Exception as error:  # noqa: BLE001 - any backend error is a refusal
        return (PROBE_ERROR, f"{type(error).__name__}: {error}")


def storage_mtime(storage, name):
    """The storage's own modification time, or None when it will not say.

    Only ever used as a *hold*: an unknown or recent time keeps a file in
    place for this fire. It is never evidence that an old file is an orphan.
    """
    try:
        return storage.get_modified_time(name)
    except Exception:  # noqa: BLE001 - an unknown mtime holds and never frees
        return None


def delete_file(storage, name):
    """Remove one file through the storage API.

    Returns:
        tuple: ``(DELETED|ABSENT|REFUSED, error)``. A storage which refuses
        (``OSError`` and friends) keeps the durable intent for a later fire;
        a file which was not there after all is ``ABSENT`` — the idempotent
        retry of a half-finished fire, not a failure.
    """
    try:
        storage.delete(name)
        return (DELETED, None)
    except FileNotFoundError:
        return (ABSENT, None)
    except Exception as error:  # noqa: BLE001 - any backend error is a refusal
        return (REFUSED, f"{type(error).__name__}: {error}")


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------

def _walk_listing(storage, directory):
    """One level's listing — or the refusal which bounds the whole walk."""
    try:
        return storage.listdir(directory)
    except FileNotFoundError:
        return [], []
    except Exception as error:  # noqa: BLE001 - a refusal is reported and fatal
        raise MediaInventoryError(
            f"storage refused to list {directory}: "
            f"{type(error).__name__}: {error}") from error


def _collect_level_files(entries, directory, namespace, found, seen,
                         max_entries):
    """Counts one level's entries and collects its namespace files.

    Returns:
        int: the running entry count — the bound is the whole tree's, never
        one directory's, so it is carried through the walk.
    """
    for entry in entries:
        seen += 1
        if seen > max_entries:
            raise MediaInventoryError(
                f"more than {max_entries} entries below "
                f"{namespace.prefix} — raise the bound to walk it")
        name = posixpath.join(directory, entry)
        if validate_name(name) is None \
                and _PATTERNS[namespace.id].match(name):
            found.append(name)
    return seen


def walk_storage(storage, namespace, *, max_entries):
    """Every stored file name below ``namespace.prefix``, bounded.

    Depth- and entry-bounded so a broken tree cannot hang a fire. Hitting a
    bound or meeting a refusal raises :class:`MediaInventoryError` rather than
    answering with a truncated list: the caller reports the namespace as not
    scanned, and an operator's orphan counts never silently under-report.
    """
    if namespace.prefix is None:
        return []
    found = []
    queue = [(namespace.prefix, 0)]
    seen = 0
    while queue:
        directory, depth = queue.pop()
        if depth > 4:
            raise MediaInventoryError(
                f"{namespace.prefix} is nested deeper than four levels — "
                "refusing to walk further")
        directories, entries = _walk_listing(storage, directory)
        seen = _collect_level_files(
            entries, directory, namespace, found, seen, max_entries)
        queue.extend((posixpath.join(directory, d), depth + 1)
                     for d in directories)
    return found


@dataclass(frozen=True)
class OrphanCandidate:
    """A stored file no row answers for — the future deletion intent (#1501)."""

    name: str
    namespace: str
    source: str  # 'storage' (tree walk) or 'history' (owner row gone)


def _collect_namespace_names(storage, ns, current, refused, *,
                             max_list_entries, max_reference_names):
    """Both evidence sources of one namespace — refusals go to ``refused``.

    Returns:
        dict: the candidate names seen, each mapped to its first source
        (``'storage'`` or ``'history'``), the order the sources are asked in.
    """
    names = {}
    try:
        for name in walk_storage(storage, ns,
                                 max_entries=max_list_entries):
            names.setdefault(name, "storage")
    except MediaInventoryError as error:
        refused.append((ns.prefix, str(error)))
    try:
        for name in history_orphan_names(
                ns, current, max_reference_names=max_reference_names):
            names.setdefault(name, "history")
    except MediaInventoryError as error:
        refused.append((ns.id, str(error)))
    return names


def _candidate_or_refusal(name, source, ns, storage, current, protected,
                          now, min_age):
    """One name's verdict: a candidate, a refusal, or silence (still held)."""
    if name in current or name in protected:
        return None, None
    reason = validate_deletable_name(name)
    if reason is not None:
        return None, (name, reason)
    if source == "storage":
        mtime = storage_mtime(storage, name)
        if mtime is None or mtime > now - min_age:
            return None, None  # in-flight writer hold — never a verdict
    return OrphanCandidate(name, ns.id, source), None


def orphan_candidates(*, storage, now, min_age, namespace_ids=None,
                      max_list_entries, max_reference_names, limit=None):
    """The stored files no row answers for, per the inventory's allowlist.

    Both sources of orphan evidence are taken: the storage tree of every
    deletable namespace — a file nothing names anymore, held back while its
    storage time is younger than ``min_age``, because an in-flight writer must
    not lose its file between save and commit — and the historical rows whose
    owner is gone. Shared files, active references and the history of living
    owners are never candidates, whatever their age.

    Returns:
        tuple: ``(candidates, refused)`` — :class:`OrphanCandidate` rows in
        stable (namespace, name) order, and ``(what, reason)`` pairs for what
        could not be scanned or failed validation (reported, never deleted).
    """
    current, protected = referenced_name_sets(
        max_reference_names=max_reference_names)
    candidates, refused = [], []
    for ns in deletable_namespaces(namespace_ids):
        names = _collect_namespace_names(
            storage, ns, current, refused,
            max_list_entries=max_list_entries,
            max_reference_names=max_reference_names)
        for name in sorted(names):
            candidate, refusal = _candidate_or_refusal(
                name, names[name], ns, storage, current, protected,
                now, min_age)
            if refusal is not None:
                refused.append(refusal)
            if candidate is not None:
                candidates.append(candidate)
    candidates.sort(key=lambda c: (c.namespace, c.name))
    if limit is not None:
        candidates = candidates[:limit]
    return candidates, refused


# --------------------------------------------------------------------------
# the missing-reference report (rows naming files which are not there)
# --------------------------------------------------------------------------

def _missing_row(ns, model, pk, name, storage):
    """One row's finding when its probe answers absence or refusal."""
    status, error = probe(storage, name)
    if status == ABSENT:
        return {"namespace": ns.id, "model": model._meta.label,
                "pk": str(pk), "name": name, "finding": "missing"}
    if status == PROBE_ERROR:
        return {"namespace": ns.id, "model": model._meta.label,
                "pk": str(pk), "name": name, "finding": "refused",
                "error": error}
    return None


def _scan_model_rows(ns, model, storage, rows, scanned, limit):
    """Probes one model's rows, accumulating findings into ``rows``.

    Returns:
        tuple: ``(scanned, truncated)`` — the running count and whether the
        limit cut the report short.
    """
    qs = model._default_manager.exclude(
        **{ns.field_name: ""}).exclude(
        **{ns.field_name: None}).values_list(
        "pk", ns.field_name).order_by("pk")
    for pk, name in qs.iterator():
        scanned += 1
        if limit is not None and scanned > limit:
            return scanned - 1, True
        row = _missing_row(ns, model, pk, name, storage)
        if row is not None:
            rows.append(row)
    return scanned, False


def missing_reference_report(*, storage, namespace_ids=None, limit=None):
    """Rows whose stored document is gone — reported, never touched (#1150).

    Walks every inventoried column and probes the named file. A file which is
    absent is reported as ``missing``; a storage which refuses to answer is
    reported as ``refused`` and is *not* counted as missing — the two decide
    different things (damaged record vs damaged storage), which is exactly
    what the collapse in ``check_xml_backups`` blurred. Nothing here clears a
    field or deletes a row: the live reference is kept and its loss reported.
    """
    if namespace_ids is not None:
        # validate ids even when only reporting (unknown id is a typo)
        deletable_namespaces(namespace_ids)
        selected = [ns for ns in MEDIA_NAMESPACES if ns.id in set(namespace_ids)]
    else:
        selected = list(MEDIA_NAMESPACES)
    rows, scanned = [], 0
    for ns in selected:
        for model in storage_models(ns):
            scanned, truncated = _scan_model_rows(
                ns, model, storage, rows, scanned, limit)
            if truncated:
                return rows, scanned, True
    return rows, scanned, False

"""Temporary performance patch for JSON:API serialization.

Background and measurements: https://github.com/mrmap-community/mrmap/issues/2289

Two dependencies redo static work on every rendered relationship:

* :mod:`inflection` does not memoize its pure transformation functions, so
  the same handful of model and field names runs through the full regex rule
  tables thousands of times per request (measured 40-54 % of JSON:API
  serialization CPU on the registry list endpoints).
* ``rest_framework_json_api.relations.ResourceRelatedField`` re-resolves the
  resource type from ``included_serializers`` on every relationship render,
  although the result is static per (parent serializer class, field name,
  JSON:API format settings) — ``included_serializers`` are class attributes.

Both are patched here via :func:`apply`, which is called from
``extras.apps.MainConfig.ready()``. The patch produces payload-identical
responses (verified with canonically sorted payload hashes across the
registry and accounts endpoints, modulo the per-request ``meta.systemTime``).

Important keying detail: the memo key uses the serializer returned by
``get_parent_serializer()`` — **not** ``type(self.parent)``. For children of
``ManyRelatedField`` wrappers the parent serializer is the *grandparent*, so
keying on the direct parent field collides between outer serializers that
share the same many-field class (observed live: ``layers`` resolving to both
``Layer`` and ``None``, ``operation_urls`` to three different types).

Remove this module — and the ``ready()`` hook — once the upstream releases
are in our dependencies:

* https://github.com/jpvanhal/inflection/pull/96
* https://github.com/django-json-api/django-rest-framework-json-api/pull/1368
"""

import functools
import logging
import os

logger = logging.getLogger(__name__)

#: Set to ``"0"``/``"false"`` in the environment to disable the patch
#: (e.g. to reproduce pre-patch behaviour in production).
ENV_SWITCH = "MRMAP_JSONAPI_PERF_PATCH"

#: All public inflection functions; they are pure — results depend only on
#: the module level rule tables.
_INFLECTION_FUNCTIONS = (
    "camelize",
    "dasherize",
    "humanize",
    "ordinal",
    "ordinalize",
    "parameterize",
    "pluralize",
    "singularize",
    "tableize",
    "titleize",
    "transliterate",
    "underscore",
)

_applied = False


def apply() -> None:
    """Install the caches. Idempotent; safe to call from ``AppConfig.ready()``."""
    global _applied
    if _applied:
        return
    if os.environ.get(ENV_SWITCH, "1").lower() in ("0", "false", "no"):
        logger.info("jsonapi perf patch disabled via %s", ENV_SWITCH)
        return
    _cache_inflection()
    _cache_included_resource_types()
    _applied = True
    logger.info("jsonapi perf patch applied (inflection + included resource types)")


def _cache_inflection() -> None:
    import inflection

    for name in _INFLECTION_FUNCTIONS:
        fn = getattr(inflection, name, None)
        # skip missing names and functions already memoized (e.g. by a future
        # inflection release)
        if fn is None or hasattr(fn, "cache_info"):
            continue
        setattr(inflection, name, functools.lru_cache(maxsize=1024)(fn))


def _cache_included_resource_types() -> None:
    from rest_framework_json_api import relations
    from rest_framework_json_api.settings import json_api_settings
    from rest_framework_json_api.utils import get_resource_type_from_serializer

    field_class = getattr(relations, "ResourceRelatedField", None)
    original = getattr(
        field_class, "get_resource_type_from_included_serializer", None
    )
    if field_class is None or original is None:
        logger.warning(
            "jsonapi perf patch: ResourceRelatedField not found, skipping resource type cache"
        )
        return
    if getattr(original, "_jsonapi_perf_patched", False):
        return

    # module lifetime memo; keys are (field class, parent serializer class,
    # field name, format settings) — see module docstring
    cache: dict = {}

    def _resolve(field_name, includes):
        # accept both singular and plural versions of field_name
        import inflection

        for field in (
            inflection.singularize(field_name),
            inflection.pluralize(field_name),
        ):
            if field in includes.keys():
                return get_resource_type_from_serializer(includes[field])
        return None

    def cached(self):
        field_name = self.field_name or self.parent.field_name
        parent = self.get_parent_serializer()
        if parent is None:
            return None
        includes = getattr(parent, "included_serializers", dict())
        if includes is not getattr(type(parent), "included_serializers", None):
            # instance level override — not static, do not memoize
            return _resolve(field_name, includes)
        key = (
            type(self),
            type(parent),
            field_name,
            repr(json_api_settings.FORMAT_TYPES),
            repr(json_api_settings.PLURALIZE_TYPES),
        )
        if key not in cache:
            # exceptions are intentionally not cached
            cache[key] = _resolve(field_name, includes)
        return cache[key]

    cached._jsonapi_perf_patched = True  # type: ignore[attr-defined]
    cached._jsonapi_perf_original = original  # type: ignore[attr-defined]
    cached._jsonapi_perf_cache = cache  # type: ignore[attr-defined]
    field_class.get_resource_type_from_included_serializer = cached

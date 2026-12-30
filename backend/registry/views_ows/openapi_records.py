"""The OpenAPI 3.0 definition of the OGC API Records surface (#1907).

The document is built here and nowhere else; ``GET /ogcapi/records/api``
answers it and the offline contract test
(``tests/django/registry/tests_ogcapi_docs.py``) validates the built document against
the machine readable schema of the issue (``docs/ogcapi-records-schema.json``).
Building the paths from the same ``COLLECTIONS`` the views answer from is what
keeps the definition and the surface from ever disagreeing.
"""
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from registry.views_ows.records import (
    COLLECTIONS,
    MAX_ITEMS_COUNT,
    SORTABLE_ITEM_NAMES,
)

_OGCAPI_BASE = "/ogcapi/records"


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _string_param(name, description, **extra):
    return {
        "name": name,
        "in": "query",
        "description": description,
        "required": False,
        "schema": {"type": "string", **extra},
    }


def _ogcapi_path(path, operation_id, summary, description, parameters=None,
                 schemas=None):
    """One GET path of the surface, with its 200 and its refusal answers."""
    responses = {
        "200": {
            "description": "Success",
            "content": {
                media_type: {"schema": _ref(schema_name)}
                for media_type, schema_name in (schemas or {"application/json": "generic"}).items()
            },
        },
        "400": {
            "description": "The request cannot be answered as it is",
            "content": {"application/json": {"schema": _ref("exception")}},
        },
        "404": {
            "description": "The addressed document does not exist",
            "content": {"application/json": {"schema": _ref("exception")}},
        },
        "500": {
            "description": "The records could not be read",
            "content": {"application/json": {"schema": _ref("exception")}},
        },
    }
    return {
        path: {
            "get": {
                "operationId": operation_id,
                "summary": summary,
                "description": description,
                "tags": ["Records"],
                **({"parameters": parameters} if parameters else {}),
                "responses": responses,
            }
        }
    }


def _items_parameters():
    """The parameter contract of the items endpoint (record-core subset)."""
    return [
        _string_param(
            "q",
            "Free-text search over the records, the same words the CSW "
            "AnyText matches.",
        ),
        {
            "name": "bbox",
            "in": "query",
            "description": (
                "Bounding box of four or six numbers, in CRS84; only "
                "records whose spatial extent intersects it are answered."),
            "required": False,
            "style": "form",
            "explode": False,
            "schema": {
                "type": "array",
                "minItems": 4,
                "maxItems": 6,
                "items": {"type": "number"},
            },
        },
        _string_param(
            "bbox-crs",
            "The coordinate reference system of the bbox. Only CRS84 "
            "(the default) is answered.",
        ),
        _string_param(
            "datetime",
            "A RFC 3339 date-time, or an interval of two of them separated "
            "by '/', either bound open as '..'. Records whose temporal "
            "extent overlaps the interval are answered; records without a "
            "temporal extent are matched by their date stamp.",
        ),
        {
            "name": "limit",
            "in": "query",
            "description": (
                f"The maximum number of records in the answer, at most "
                f"{MAX_ITEMS_COUNT}."),
            "required": False,
            "schema": {
                "type": "integer", "minimum": 1, "maximum": MAX_ITEMS_COUNT,
            },
        },
        {
            "name": "offset",
            "in": "query",
            "description": "The number of matched records to skip.",
            "required": False,
            "schema": {"type": "integer", "minimum": 0},
        },
        _string_param(
            "sortby",
            "Sort criteria as a comma separated list, each one a name "
            "optionally suffixed ':asc' or ':desc'. Names: "
            + ", ".join(SORTABLE_ITEM_NAMES) + ".",
        ),
    ]


def _schemas():
    link = {
        "type": "object",
        "required": ["href", "rel", "type"],
        "properties": {
            "href": {"type": "string"},
            "rel": {"type": "string"},
            "type": {"type": "string"},
            "title": {"type": "string"},
        },
    }
    collection = {
        "type": "object",
        "required": ["id", "links"],
        "properties": {
            "id": {"type": "string"},
            "title": {"type": "string"},
            "description": {"type": "string"},
            "itemType": {"type": "string"},
            "crs": {"type": "array", "items": {"type": "string"}},
            "numberMatched": {"type": "integer"},
            "links": {"type": "array", "items": link},
        },
    }
    record_properties = {
        "type": "object",
        "required": ["id", "type"],
        "properties": {
            "id": {"type": "string"},
            "type": {"type": "string"},
            "title": {"type": "string"},
            "description": {"type": "string"},
            "keyword": {"type": "array", "items": {"type": "string"}},
            "language": {"type": "array", "items": {"type": "string"}},
            "datetime": {"type": "string"},
            "updated": {"type": "string"},
        },
    }
    record = {
        "type": "object",
        "required": ["id", "type", "geometry", "properties", "links"],
        "properties": {
            "id": {"type": "string"},
            "type": {"const": "Feature"},
            "conformanceClasses": {
                "type": "array", "items": {"type": "string"}},
            "geometry": {},
            "bbox": {
                "type": "array", "minItems": 4, "maxItems": 6,
                "items": {"type": "number"},
            },
            "properties": record_properties,
            "links": {"type": "array", "items": link},
        },
    }
    return {
        "landing": {
            "type": "object",
            "required": ["links"],
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "links": {"type": "array", "items": link},
            },
        },
        "conformance": {
            "type": "object",
            "required": ["conformsTo"],
            "properties": {
                "conformsTo": {
                    "type": "array", "items": {"type": "string"}},
                "links": {"type": "array", "items": link},
            },
        },
        "collections": {
            "type": "object",
            "required": ["collections"],
            "properties": {
                "collections": {
                    "type": "array", "items": collection},
                "links": {"type": "array", "items": link},
            },
        },
        "collection": collection,
        "numberMatched": {
            "type": "object",
            "required": ["numberMatched", "numberReturned"],
            "properties": {
                "numberMatched": {"type": "integer", "minimum": 0},
                "numberReturned": {"type": "integer", "minimum": 0},
            },
        },
        "items": {
            "type": "object",
            "required": ["type", "numberMatched", "numberReturned",
                         "features", "links"],
            "properties": {
                "type": {"const": "FeatureCollection"},
                "numberMatched": {"type": "integer", "minimum": 0},
                "numberReturned": {"type": "integer", "minimum": 0},
                "timeStamp": {"type": "string"},
                "features": {"type": "array", "items": record},
                "links": {"type": "array", "items": link},
            },
        },
        "record": record,
        "exception": {
            "type": "object",
            "required": ["code", "description"],
            "properties": {
                "code": {"type": "string"},
                "description": {"type": "string"},
            },
        },
        "generic": {"type": "object"},
        "link": link,
    }


def _paths():
    paths = {}
    paths.update(_ogcapi_path(
        # the landing path is keyed with the trailing slash, as every path of
        # the definition is the base plus the documented suffix of the schema
        _OGCAPI_BASE + "/", "getRecordAPILandingPage",
        "Landing page of the surface",
        "The entry point with the links to all other resources of the "
        "surface.", schemas={"application/json": "landing"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/api", "getRecordAPIDefinition",
        "This API definition",
        "The OpenAPI 3.0 definition of this surface, in JSON.",
        schemas={"application/json": "generic"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/conformance", "getRecordAPIConformance",
        "Conformance classes",
        "The OGC API conformance classes this surface declares and tests.",
        schemas={"application/json": "conformance"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/collections", "getRecordAPICollections",
        "Collections",
        "The collections of records this surface answers.",
        schemas={"application/json": "collections"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/collections/{{collectionId}}",
        "getRecordAPICollection", "One collection",
        "The description of one collection of this surface.",
        parameters=[{
            "name": "collectionId", "in": "path", "required": True,
            "schema": {"type": "string", "enum": sorted(COLLECTIONS)},
        }],
        schemas={"application/json": "collection"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/collections/{{collectionId}}/items",
        "getRecordAPIItems", "Items of a collection",
        "The records of one collection as a GeoJSON feature collection, "
        "with the mandatory record-core search predicates and deterministic "
        "paging.",
        parameters=[
            {
                "name": "collectionId", "in": "path", "required": True,
                "schema": {"type": "string", "enum": sorted(COLLECTIONS)},
            },
            *_items_parameters(),
        ],
        schemas={"application/geo+json": "items"}))
    paths.update(_ogcapi_path(
        f"{_OGCAPI_BASE}/collections/{{collectionId}}/items/{{itemId}}",
        "getRecordAPIRecord", "One record",
        "One record by its record id, as a GeoJSON feature.",
        parameters=[
            {
                "name": "collectionId", "in": "path", "required": True,
                "schema": {"type": "string", "enum": sorted(COLLECTIONS)},
            },
            {
                "name": "itemId", "in": "path", "required": True,
                "schema": {"type": "string", "format": "uuid"},
            },
        ],
        schemas={"application/geo+json": "record"}))
    return paths


@require_GET
def api_definition(request):
    """``GET /ogcapi/records/api`` — the OpenAPI 3.0 definition document."""
    return JsonResponse({
        "openapi": "3.0.3",
        "info": {
            "title": "MrMap OGC API - Records",
            "description": (
                "The read-only OGC API Records surface of the MrMap "
                "catalogue. Records are answered from the same records, "
                "queryables and paging as the CSW; the JSON:API of /api is "
                "a separate contract and is not part of this surface."),
            "version": getattr(settings, "VERSION", "0.0.0"),
            "license": {"name": "EUPL-1.2"},
        },
        "servers": [{"url": _OGCAPI_BASE, "description": "This surface"}],
        "tags": [
            {
                "name": "Records",
                "description": "The records of the MrMap catalogue.",
            },
        ],
        "paths": _paths(),
        "components": {"schemas": _schemas()},
    })

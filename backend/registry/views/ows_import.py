from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _

from drf_spectacular.utils import (OpenApiExample, OpenApiResponse,
                                   extend_schema, inline_serializer)
from rest_framework import serializers

from registry.ows_lib.atom import AtomImportError, import_atom_feed

#: the answer shape of one refused import: a stable code and its reason
_IMPORT_ERROR_SCHEMA = inline_serializer(
    name="AtomFeedImportError",
    fields={"error": serializers.DictField(child=serializers.CharField())},
)


class AtomFeedImportView(APIView):
    """The transient OWS Context of one external ATOM feed (ATOM-6, #1891).

    Answers ``{context, source_uri, feed, sections, skipped, warnings,
    truncated}`` for a posted ``{"url": ...}``: the context is a document of
    referenced resources in the export shape of the map context, so the
    frontend validator and viewer read an import exactly like an export.

    Plain JSON in both directions, like the probe response content endpoint:
    the document is an OWS Context, not a json:api resource - there is no
    resource type to name, because nothing is created. The import persists
    nothing, enrolls nothing into the registry and fetches no referenced part
    (the save path is #1280/#1284/#1285); the address is fetched over the
    guarded session, so the host policy of the deployment refuses feeds on
    internal addresses (SEC-16).

    The request parser is pinned rather than inherited: the deployment-wide
    parsers speak json:api, and this body is a plain ``{"url": ...}``.
    """

    http_method_names = ["post"]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    @extend_schema(
        operation_id="import_ows_context_atom_feed",
        request=inline_serializer(
            name="AtomFeedImportRequest",
            fields={"url": serializers.CharField(
                max_length=2048,
                help_text=_("The http(s) address of the ATOM feed; no "
                            "credentials, no redirect targets and no other "
                            "schemes are fetched."))},
        ),
        responses={
            200: inline_serializer(
                name="AtomFeedImportAnswer",
                fields={
                    "context": serializers.DictField(
                        help_text=_("The transient OWS Context document in "
                                    "the export shape of the map context.")),
                    "source_uri": serializers.CharField(),
                    "feed": serializers.DictField(
                        help_text=_("The summary of the feed with its "
                                    "declared references.")),
                    "sections": serializers.DictField(
                        help_text=_("The bounded summary of the section "
                                    "parts of the feed.")),
                    "skipped": serializers.ListField(
                        child=serializers.DictField(),
                        help_text=_("The entries which could not be "
                                    "referenced honestly, with their "
                                    "reasons.")),
                    "warnings": serializers.ListField(
                        child=serializers.CharField(),
                        help_text=_("What was refused within an answered "
                                    "entry.")),
                    "truncated": serializers.BooleanField(
                        help_text=_("Whether entries were left out by the "
                                    "bound of one import.")),
                },
            ),
            (400, "application/json"): OpenApiResponse(
                description=_("The posted url is no fetchable address."),
                response=_IMPORT_ERROR_SCHEMA),
            (403, "application/json"): OpenApiResponse(
                description=_("The feed denied the request."),
                response=_IMPORT_ERROR_SCHEMA),
            (413, "application/json"): OpenApiResponse(
                description=_("The feed exceeds the byte limit of one "
                              "import."),
                response=_IMPORT_ERROR_SCHEMA),
            (415, "application/json"): OpenApiResponse(
                description=_("The address answered no Atom content type."),
                response=_IMPORT_ERROR_SCHEMA),
            (422, "application/json"): OpenApiResponse(
                description=_("The response is no well-formed Atom feed."),
                response=_IMPORT_ERROR_SCHEMA),
            (502, "application/json"): OpenApiResponse(
                description=_("The feed was unreachable, redirected or "
                              "answered an error."),
                response=_IMPORT_ERROR_SCHEMA),
            (504, "application/json"): OpenApiResponse(
                description=_("The feed exceeded the time limit of one "
                              "import."),
                response=_IMPORT_ERROR_SCHEMA),
        },
        examples=[
            OpenApiExample(
                "feed address",
                value={"url": "https://example.gov/geodata/atoms/inspire"},
                request_only=True),
            OpenApiExample(
                "transient context of one feed",
                value={
                    "context": {
                        "type": "FeatureCollection",
                        "id": "urn:uuid:6f1c4b3a-8f2a-4c1e-9d70-"
                              "3b5e0a6c9f24",
                        "properties": {
                            "title": "Geodaten Seen",
                            "lang": "de",
                            "updated": "2026-12-01T09:00:00Z",
                            "links": {"profiles": [
                                "http://www.opengis.net/spec/"
                                "owc-geojson/1.0/req/core"]},
                        },
                        "features": [{
                            "type": "Feature",
                            "id": "de.by:nat2000:de-6013-341",
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [[[7.0, 51.0], [8.0, 51.0],
                                                [8.0, 52.0], [7.0, 52.0],
                                                [7.0, 51.0]]],
                            },
                            "properties": {
                                "title": "Lake Constance",
                                "updated": "2026-12-01T09:00:00Z",
                                "identifier": "de.by:nat2000:de-6013-341",
                                "provider": "Environmental Agency",
                                "crs": "EPSG:4258",
                                "crs_alternatives": ["EPSG:25833"],
                                "formats": [
                                    "application/gml+xml; version=3.2"],
                                "links": {"data": [{
                                    "rel": "item",
                                    "href": "https://example.gov/wfs/seen"
                                            "?OUTPUTFORMAT=application/json",
                                    "type": "application/json",
                                }]},
                                "offerings": [{
                                    "code": "http://www.opengis.net/spec/"
                                            "owc-geojson/1.0/req/wfs",
                                    "operations": [{
                                        "code": "GetFeature",
                                        "method": "GET",
                                        "href": "https://example.gov/wfs"
                                                "/seen",
                                        "active": True,
                                        "type": "application/gml+xml; "
                                                "version=3.2",
                                    }],
                                    "outputFormats": [
                                        "application/gml+xml; version=3.2"],
                                    "defaultCrs": "EPSG:4258",
                                    "otherCrs": ["EPSG:25833"],
                                }],
                            },
                        }],
                    },
                    "source_uri":
                        "https://example.gov/geodata/atoms/inspire",
                    "feed": {
                        "id": "urn:uuid:9a2c6d8a-0b47-4e11-8f0a-"
                              "6c2d5b9e4a17",
                        "title": "Geodaten Seen",
                        "subtitle": "Atom feed of the lake dataset",
                        "rights": "CC BY 4.0",
                        "updated": "2026-12-01T09:00:00Z",
                        "author": "Environmental Agency",
                        "links": [{
                            "rel": "items",
                            "href": "https://example.gov/geodata/atoms/"
                                    "inspire",
                            "type": "application/atom+xml",
                        }],
                    },
                    "sections": {
                        "total": 1,
                        "returned": 1,
                        "truncated": False,
                        "links": [{
                            "href": "https://example.gov/wfs/seen"
                                    "?bbox=7,51,8,52",
                            "type": "application/gml+xml; version=3.2",
                        }],
                    },
                    "skipped": [],
                    "warnings": [],
                    "truncated": False,
                },
                response_only=True),
            OpenApiExample(
                "refused feed",
                value={
                    "error": {
                        "code": "not_a_feed",
                        "message": "the document is not an Atom feed",
                    },
                },
                response_only=True,
                status_codes=["400", "403", "413", "415", "422", "502",
                              "504"]),
        ],
    )
    def post(self, request, *args, **kwargs):
        """Import the feed at the posted url; see the class docstring."""
        url = request.data.get("url") if isinstance(request.data, dict) \
            else None
        if not isinstance(url, str) or not url.strip():
            return JsonResponse(
                {"error": {
                    "code": "invalid_url",
                    "message": str(_("a non empty string member \"url\" is "
                                     "required"))}},
                status=400)
        try:
            payload = import_atom_feed(url)
        except AtomImportError as error:
            return JsonResponse(
                {"error": {"code": error.code, "message": error.message}},
                status=error.status)
        return JsonResponse(payload)

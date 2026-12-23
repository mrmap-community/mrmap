from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django.http import JsonResponse

from registry.ows_lib.atom import AtomImportError, import_atom_feed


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

    def post(self, request, *args, **kwargs):
        """Import the feed at the posted url; see the class docstring."""
        url = request.data.get("url") if isinstance(request.data, dict) \
            else None
        if not isinstance(url, str) or not url.strip():
            return JsonResponse(
                {"error": {
                    "code": "invalid_url",
                    "message": "a non empty string member \"url\" is "
                               "required"}},
                status=400)
        try:
            payload = import_atom_feed(url)
        except AtomImportError as error:
            return JsonResponse(
                {"error": {"code": error.code, "message": error.message}},
                status=error.status)
        return JsonResponse(payload)

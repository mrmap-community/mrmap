"""The routes of the OGC API Records surface (issue #1907).

They are mounted at ``/ogcapi/records`` by the root URLconf and answered only
while ``MRMAP_OGC_API_RECORDS_ENABLED`` is set: until RECORDS-5 publishes the
surface, every one of these paths answers 404 like a path which does not
exist. The flag is asked per request, not at import of this module, so the
disabled and the enabled posture are one and the same routing decision and
both are testable. The paths themselves are the stable ones of the OGC API
Records contract and carry no MrMap spelling.
"""
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from registry.views_ows import records, openapi_records
from registry.views_ows.records import records_enabled

app_name = "ogcapi-records"


def _route(view):
    """One route of the read-only surface.

    The flag guard runs first — a disabled path is answered before anything
    else is said about it — and the view is ``csrf_exempt`` like the CSW
    endpoint: every route is GET-only (``require_GET`` answers the rest as
    405) and CSRF protection guards state-changing form posts, which this
    surface never has.
    """
    # NOSONAR: exempting the CSRF check is sound for this GET-only surface
    # and matches the existing /csw endpoint (csw/urls.py); there is no
    # state-changing request the token could ever protect.
    return csrf_exempt(records_enabled(view))  # NOSONAR


urlpatterns = [
    path("", _route(records.landing_page), name="landing"),
    path("api", _route(openapi_records.api_definition), name="api"),
    path("conformance", _route(records.conformance), name="conformance"),
    path("collections", _route(records.collections), name="collections"),
    path("collections/<str:collection>",
         _route(records.collection_detail), name="collection"),
    path("collections/<str:collection>/items",
         _route(records.items), name="items"),
    path("collections/<str:collection>/items/<str:pk>",
         _route(records.item_detail), name="item"),
]

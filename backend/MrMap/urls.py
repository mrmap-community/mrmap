"""MrMap URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.1/topics/http/urls/
Examples:
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='auth:dashboard')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from accounts.views.auth import LoginView, LogoutView, SessionView
from csw.views import CswServiceView
from django.conf import settings
from django.conf.urls import include
from django.contrib import admin
from django.urls import path, re_path
from django.views.decorators.cache import cache_page
from drf_spectacular.views import SpectacularSwaggerView
from extras.schema_views import RevalidatableOpenApiSchemaView
from mapbender_compatibility.views import MapBenderSearchApi
from registry.proxy.resource_capabilities import \
    (WebFeatureServiceFeatureTypeCapabilities,
     WebMapServiceLayerCapabilities)
from registry.proxy.wfs_proxy import WebFeatureServiceProxy
from registry.proxy.wms_proxy import WebMapServiceProxy
from registry.views_ows.mapcontext import (OwsContextIdentifierView,
                                           OwsContextView)
from system.views import (MEDIA_PRIVATE_URL_PATTERN,
                          PrivateMediaNotFoundView, ProtectedServeView)

urlpatterns = [
    path("django-admin/", admin.site.urls),
    # translation support
    path("i18n/", include("django.conf.urls.i18n")),
    # REST API
    # registry api urls
    path("api/system/", include("system.urls", namespace="system")),
    path("api/registry/", include("registry.urls", namespace="registry")),
    path("api/accounts/", include("accounts.urls", namespace="accounts")),
    path("api/notify/", include("notify.urls", namespace="notify")),
    path("api/schema",
         cache_page(timeout=60 * 15,
                    cache="local-memory")(RevalidatableOpenApiSchemaView.as_view()),
         name="openapi-schema"),

    path('api/schema/swagger-ui',
         SpectacularSwaggerView.as_view(url_name='openapi-schema'), name='swagger-ui'),
    # ows views
    path("mrmap-proxy/wms/<uuid:pk>",
         WebMapServiceProxy.as_view(),
         name="wms-operation"),
    path("mrmap-proxy/wfs/<uuid:pk>",
         WebFeatureServiceProxy.as_view(),
         name="wfs-operation"),
    # capabilities of a single layer or feature type, the service of the resource
    # is read out of the registry over the resource, see
    # registry/proxy/resource_capabilities.py
    path("mrmap-proxy/wms/layer/<uuid:layer_pk>",
         WebMapServiceLayerCapabilities.as_view(),
         name="wms-layer-capabilities"),
    path("mrmap-proxy/wfs/featuretype/<uuid:featuretype_pk>",
         WebFeatureServiceFeatureTypeCapabilities.as_view(),
         name="wfs-featuretype-capabilities"),
    path("mrmap-proxy/ows/<int:pk>",
         OwsContextView.as_view(),
         name="ows-context-detail"),
    path("mrmap-proxy/ows/<uuid:identifier>",
         OwsContextIdentifierView.as_view(),
         name="ows-context-identifier-detail"),
    # the machine/API token path (#835): Basic credentials in, a token the
    # caller keeps itself out; the browser uses the session endpoint below
    path('api/auth/login', LoginView.as_view()),
    path('api/auth/logout', LogoutView.as_view()),
    # the browser session of the SPA (#835, accepted decision Q8=B): POST opens
    # it, GET asks whether this browser has one, DELETE closes it server-side
    path('api/auth/session', SessionView.as_view()),

    path("csw",
         CswServiceView.as_view(),
         name="csw-endpoint"),

    # OGC API Records (issue #1907). Mounted always and answered only while the
    # surface is enabled: it stays unpublished until RECORDS-4 (authorization)
    # and RECORDS-5 (publish) are done, and while the feature flag is off every
    # one of its paths answers 404 like a path which does not exist. The stable
    # /ogcapi/records prefix is the OGC API contract; it carries no
    # MrMap-internal spelling.
    # re_path, not path: the prefix is itself a document (the landing page), so
    # the mount has to answer the bare prefix too. A trailing slash in a path()
    # mount would drop that document, no slash would leave the slash of every
    # sub-path in the remainder the included patterns are matched against.
    re_path(r'^ogcapi/records/?',
            include('registry.urls_ogcapi', namespace='ogcapi-records')),

    path("mapbender/search",
         MapBenderSearchApi.as_view(),
         name="mapbender-search")

]

# the private subpaths of the media root are refused by a rule of their own and
# before the media route below, so that the development route which static()
# adds answers them the same way; the pattern is built from the policy in
# system.views so route and view can never name different sets (#888, #1447)
urlpatterns.append(
    re_path(
        MEDIA_PRIVATE_URL_PATTERN,
        PrivateMediaNotFoundView.as_view(),
        name="media-private-not-served",
    )
)


if settings.DEBUG and not settings.TESTING:
    from django.conf import settings
    from django.conf.urls.static import static

    # The settings decide once, when they are imported, whether the toolbar is an
    # installed app. This branch reads DEBUG and TESTING again and a test may
    # override both to reach the development media route below; the imported apps
    # are what tells whether the toolbar is really there, and its urls import a
    # model which fails when the app was never installed.
    if "debug_toolbar" in settings.INSTALLED_APPS:
        import debug_toolbar

        urlpatterns.append(path("__debug__/", include(debug_toolbar.urls)))

    # to enable possibility to open media files during development (images, documents, etc)
    urlpatterns += static(settings.MEDIA_URL,
                          view=ProtectedServeView.as_view(),
                          document_root=settings.MEDIA_ROOT)

else:
    urlpatterns.append(
        re_path(
            r'^media/(?P<path>.*)$',
            ProtectedServeView.as_view(),
            {'document_root': settings.MEDIA_ROOT}
        ),
    )

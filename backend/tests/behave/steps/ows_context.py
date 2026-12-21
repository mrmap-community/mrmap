"""Domain steps of the OWS Context export scenarios of #1281.

The pattern is the one ``object_permissions.py`` sets: ``Given`` steps create
the grants a scenario asserts upon, ``Then`` steps read what the answer
carried or revert a row change. The export of
``features/json:api/registry/mapcontext/ows/`` answers the content of a map
context - its layer titles, the operation ``href``s of its services, the
authors of its history - so it is answered for the holder of that row's view
grant only. The scenarios name the actor's grant instead of relying on the
head start the fixture users' groups have.
"""
from behave import given, then
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from extras.permissions import set_public
from guardian.shortcuts import assign_perm, remove_perm
from registry.models.mapcontext import MapContext, MapContextLayer

#: the first map context of ``test_mapcontext.json``, the row the feature's
#: endpoint asks for
MAP_CONTEXT_PK = 1

#: the first entry of that context, the one entry of the document which binds
#: a service: its rendering layer's service answers the operation ``href``s
EXPORT_ENTRY_PK = 1

#: the strings the export of that row answers: its abstract and the api id of
#: its layers. None of them may travel with a refusal
DOCUMENT_MARKERS = (b'MapContext1', b'/api/registry/mapcontextlayers/')


@given('the user "{username}" is member of a group granted the map context')
def grant_map_context_view_to_group(context, username):
    user = get_user_model().objects.get(username=username)
    granted, _ = Group.objects.get_or_create(name="Granted MapContext Admins")
    user.groups.add(granted)
    assign_perm("registry.view_mapcontext", granted,
                MapContext.objects.get(pk=MAP_CONTEXT_PK))


@given('the map context is public')
def make_map_context_public(context):
    # the platform's one statement of "anyone may view this" (#739): the view
    # grant of the anonymous viewer role group. The guard of ``accounts.utils``
    # is part of the step: a scenario asks for publicity, it does not promise
    # the rows of migration 0009 were loaded beside it
    from accounts.utils import ensure_anonymous_viewer

    ensure_anonymous_viewer()
    set_public(MapContext.objects.get(pk=MAP_CONTEXT_PK), True)


@then('the map context is not public anymore')
def withdraw_map_context_publicity(context):
    """Take the anonymous grant back, so it does not leak into siblings."""
    set_public(MapContext.objects.get(pk=MAP_CONTEXT_PK), False)


@given('the user "{username}" is member of a group granted the view on the export\'s WMS')
def grant_wms_view_to_group(context, username):
    """Share the service whose URLs the export answers (#1281).

    The operation ``href``s of the document come from the service of the
    rendering layer of its first entry; the export asks that service's own
    view grant for them, so a scenario which expects them hands it out the
    way the platform shares a service: a grant over the row to a group.
    """
    user = get_user_model().objects.get(username=username)
    granted, _ = Group.objects.get_or_create(name="Granted OWS WMS Viewers")
    user.groups.add(granted)
    service = MapContextLayer.objects.get(pk=EXPORT_ENTRY_PK).rendering_layer.service
    assign_perm(f"registry.view_{service._meta.model_name}", granted, service)


@then('the group grant of the map context is revoked')
def revoke_map_context_view(context):
    """Take the group's grant back, as the platform does it: ``remove_perm``."""
    remove_perm("registry.view_mapcontext",
                Group.objects.get(name="Granted MapContext Admins"),
                MapContext.objects.get(pk=MAP_CONTEXT_PK))


@then('the answer carries no map context document')
def answer_carries_no_map_context_document(context):
    content = context.response.content
    for marker in DOCUMENT_MARKERS:
        context.test.assertNotIn(
            marker, content,
            f'the refusal answered "{marker.decode()}" of the very document '
            f'it refuses')

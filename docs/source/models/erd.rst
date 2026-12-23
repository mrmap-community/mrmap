.. _erd:

=====================================
Entity Relationship Diagram (ERD)
=====================================

A representative entity relationship diagram of the core registry model graph:
the three concrete OGC services, the elements parsed out of their capabilities
documents, and the security rows the proxy hangs off each service. It is
**generated, not authored** - the dot source below is in the shape
``django_extensions``' ``graph_models`` command writes, from the same models
this section documents through autodoc (:ref:`models`), so it cannot drift into
a picture of software that no longer exists without the regeneration step
saying so.

Representative means representative: a handful of columns per model and the
relationships that carry the service lifecycle. The complete graph of an
installation is one command away (below), and the hand-drawn architecture
diagrams under ``docs/images/`` (``erm.drawio`` and friends) remain the place
for whole-system views.

The diagram
===========

Like every diagram in this portal, the source *is* the artifact: a build with
the Graphviz ``dot`` binary on PATH renders it through
``sphinx.ext.graphviz``, and a build without it - the portal build, which
installs no application dependencies and no system packages - shows the source
instead of silently dropping the section (#1597).

.. graphviz::

   digraph model_graph {
     // Dotfile by Django-Extensions graph_models

     fontname = "Roboto"
     fontsize = 8
     splines  = true
     rankdir = "TB"

     node [
       fontname = "Roboto"
       fontsize = 8
       shape = "plaintext"
     ]

     edge [
       fontname = "Roboto"
       fontsize = 8
     ]

     // Labels
     subgraph cluster_registry {
       label=<
             <table border="0" cellborder="0" cellspacing="0">
               <tr><td align="center"><b>App: registry</b></td></tr>
             </table>
       >;
       color = "#222222";
       style = "dotted";
       fontcolor = "#222222";

       registry_models_service_WebMapService [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">WebMapService</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">OgcService</td></tr>
             <tr><td align="left" port="_attr">version</td><td align="left">PositiveSmallIntegerField</td></tr>
             <tr><td align="left" port="_attr">service_url</td><td align="left">URLField</td></tr>
             <tr><td align="left" port="_attr">is_active</td><td align="left">BooleanField</td></tr>
             <tr><td align="left" port="_attr">hits</td><td align="left">PositiveIntegerField</td></tr>
           </table>
         >];

       registry_models_service_WebFeatureService [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">WebFeatureService</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">OgcService</td></tr>
             <tr><td align="left" port="_attr">version</td><td align="left">PositiveSmallIntegerField</td></tr>
             <tr><td align="left" port="_attr">service_url</td><td align="left">URLField</td></tr>
             <tr><td align="left" port="_attr">is_active</td><td align="left">BooleanField</td></tr>
           </table>
         >];

       registry_models_service_CatalogueService [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">CatalogueService</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">OgcService</td></tr>
             <tr><td align="left" port="_attr">version</td><td align="left">PositiveSmallIntegerField</td></tr>
             <tr><td align="left" port="_attr">service_url</td><td align="left">URLField</td></tr>
             <tr><td align="left" port="_attr">is_active</td><td align="left">BooleanField</td></tr>
           </table>
         >];

       registry_models_service_Layer [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">Layer</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">ServiceElement</td></tr>
             <tr><td align="left" port="_attr">title</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">is_queryable</td><td align="left">BooleanField</td></tr>
             <tr><td align="left" port="_attr">is_opaque</td><td align="left">BooleanField</td></tr>
           </table>
         >];

       registry_models_service_FeatureType [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">FeatureType</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">ServiceElement</td></tr>
             <tr><td align="left" port="_attr">title</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">describe_feature_type_document</td><td align="left">TextField</td></tr>
           </table>
         >];

       registry_models_service_FeatureTypeProperty [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">FeatureTypeProperty</font></b></td></tr>
             <tr><td align="left" port="_attr">name</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">data_type</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">min_occurs</td><td align="left">IntegerField</td></tr>
             <tr><td align="left" port="_attr">max_occurs</td><td align="left">IntegerField</td></tr>
             <tr><td align="left" port="_attr">required</td><td align="left">BooleanField</td></tr>
           </table>
         >];

       registry_models_security_WebMapServiceAuthentication [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">WebMapServiceAuthentication</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">ServiceAuthentication</td></tr>
             <tr><td align="left" port="_attr">username</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">auth_type</td><td align="left">CharField</td></tr>
           </table>
         >];

       registry_models_security_AllowedWebMapServiceOperation [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">AllowedWebMapServiceOperation</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">AllowedOperation</td></tr>
             <tr><td align="left" port="_attr">description</td><td align="left">CharField</td></tr>
             <tr><td align="left" port="_attr">allowed_area</td><td align="left">MultiPolygonField</td></tr>
           </table>
         >];

       registry_models_security_WebMapServiceProxySetting [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">WebMapServiceProxySetting</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">ProxySetting</td></tr>
             <tr><td align="left" port="_attr">camouflage</td><td align="left">BooleanField</td></tr>
             <tr><td align="left" port="_attr">log_response</td><td align="left">BooleanField</td></tr>
           </table>
         >];
     }

     subgraph cluster_accounts {
       label=<
             <table border="0" cellborder="0" cellspacing="0">
               <tr><td align="center"><b>App: accounts</b></td></tr>
             </table>
       >;
       color = "#222222";
       style = "dotted";
       fontcolor = "#222222";

       accounts_models_groups_Organization [label=<
           <table border="0" cellborder="0" cellspacing="0">
             <tr><td colspan="2" align="center"><b><font point-size="10">Organization</font></b></td></tr>
             <tr><td align="left" port="_base">base</td><td align="left">Group</td></tr>
             <tr><td align="left" port="_attr">description</td><td align="left">TextField</td></tr>
           </table>
         >];
     }

     // Relations
     registry_models_service_Layer -> registry_models_service_WebMapService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">service</td><td align="left">ForeignKey</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_service_FeatureType -> registry_models_service_WebFeatureService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">service</td><td align="left">ForeignKey</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_service_FeatureTypeProperty -> registry_models_service_FeatureType [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">feature_type</td><td align="left">ForeignKey</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_security_WebMapServiceAuthentication -> registry_models_service_WebMapService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">service</td><td align="left">OneToOneField</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_security_AllowedWebMapServiceOperation -> registry_models_service_WebMapService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">secured_service</td><td align="left">ForeignKey</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_security_AllowedWebMapServiceOperation -> registry_models_service_Layer [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">secured_layers</td><td align="left">ManyToManyField</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_security_WebMapServiceProxySetting -> registry_models_service_WebMapService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">secured_service</td><td align="left">OneToOneField</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_service_WebMapService -> accounts_models_groups_Organization [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">owner</td><td align="left">ForeignKey</td></tr>
         </table>
       > , arrowhead = "onormal"];

     registry_models_service_WebMapService -> registry_models_service_WebMapService [label=<
         <table border="0" cellborder="0" cellspacing="0">
           <tr><td align="left">update_candidate_of</td><td align="left">OneToOneField</td></tr>
         </table>
       > , arrowhead = "onormal"];

Regenerating it
===============

The generator is the upstream management command - ``django-extensions`` is a
pinned backend dependency and ``django_extensions`` is in ``INSTALLED_APPS``,
so there is nothing to install beyond the ordinary backend environment, and
nothing custom between the models and the picture. From a checkout with the
development stack running (#1036 compose layout):

.. code-block:: console

    # the dot source, straight to stdout - the shape a portal build shows
    $ docker compose exec django python manage.py graph_models registry accounts \
        -I WebMapService,WebFeatureService,CatalogueService,Layer,FeatureType,FeatureTypeProperty,WebMapServiceAuthentication,AllowedWebMapServiceOperation,WebMapServiceProxySetting,Organization \
        -g > /tmp/mrmap_erd.dot

    # or render the full graph to an image (needs pygraphviz or pydot, and the
    # Graphviz binaries, in the container that runs the command)
    $ docker compose exec django python manage.py graph_models -a -g \
        -o /tmp/mrmap_erd.svg

Two honest caveats:

- The excerpt above is a *representative* selection in the output shape of this
  command, not a byte-for-byte capture of one run: the two comment lines the
  command prefixes with its own creation timestamp and CLI options are left out,
  as they differ per run. The commands above are the authority for the whole
  graph, and the model reference (:ref:`models`) is the authority for every
  column.
- An SVG rendered inside the container lands in the container. Copying a
  regenerated image into the repository, or wiring the command into CI, would
  be new generated artifact and new tooling; neither is part of this page and
  both await a maintainer decision.

.. _models:

=================
Mr Map Models
=================

Model Index
############

.. toctree::
   :glob:
   :maxdepth: 4

   service
   security
   erd

Model Summary
#############

The same reference as above, indexed the standard Sphinx way: ``autosummary``
generates one stub page per model when the build runs with the application
importable (``MRMAP_DOCS_AUTODOC=on`` or ``auto`` mode with the backend
installed), and the portal's extension replaces the table with a placeholder
naming the modules when it does not - the same single decision that governs
:ref:`api-generated-vs-authored`. The stubs are written under ``_autosummary``
beside this page and are excluded from the sources (#1599); this list is
representative, not exhaustive.

.. autosummary::
   :toctree: _autosummary

   registry.models.service.WebMapService
   registry.models.service.WebFeatureService
   registry.models.service.CatalogueService
   registry.models.service.Layer
   registry.models.service.FeatureType
   registry.models.service.FeatureTypeProperty
   registry.models.security.ServiceAuthentication
   registry.models.security.AllowedWebMapServiceOperation
   registry.models.security.ProxySetting
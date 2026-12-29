.. _untrusted-script-assets:

====================================
Checked-in assets and loaded scripts
====================================

This page closes the seven ``js/functionality-from-untrusted-source`` code
scanning alerts of #2027 which CodeQL reported against ``develop``. It records
how the findings were mapped to one checked-in asset, what that asset was
exposed to in a deployment, and which regression keeps the answer honest.

What the alerts are
###################

The query answers one question about HTML it extracts script from: does the
page execute code which comes from a host the project does not own? Every
``<script src>`` of a third-party host is a finding unless the host is on
CodeQL's built-in trust list, and severity is *unknown* because the tool cannot
judge what the loaded code does.

The alert locations were not readable during triage, so the findings were
mapped from the source instead. Exactly one checked-in HTML document loads
scripts from another host at all:

``docker/mapserver/shapefiles/countries/ne_110m_admin_0_countries.README.html``
    The download page of naturalearthdata.com, delivered inside the vendor's
    zip archive of the Natural Earth "Admin 0 - Countries, 110m" dataset and
    committed together with the extracted shapefiles. It is an ordinary
    WordPress page of that website and loads seven scripts which are not
    inside an Internet-Explorer conditional comment - the theme's
    ``suckerfish.js``, the gallery's ``mootools``, two ``jd.gallery`` scripts,
    ``jquery-1.2.6.min.js``, ``jquery.dataTables.js`` and ``wp-embed.min.js``,
    all of ``www.naturalearthdata.com`` and all over **plain HTTP**. The two
    scripts of the conditional comment (``ie7-js`` for IE 7, ``pngfix.js``)
    and ``element.js`` of ``translate.google.com`` are the only remaining
    script loads, which is why the count of the query is seven and not ten.

No other document of the repository is a candidate: the OpenLayers fixture of
``docs/fixtures/atom`` loads its scripts relatively (same origin) and the CSW
debug template loads none.

Why it was deleted rather than repaired
#######################################

The file had no function. Nothing in the repository references it: the map file
``docker/mapserver/mapfiles/wfs_test_data.map`` names the shapefile base name
in ``DATA``, the mount of the directory is

.. code-block:: yaml

   - type: bind
     source: ./docker/mapserver/shapefiles
     target: /etc/mapserver/shapefiles

and MapServer answers as a CGI - no location of the stack serves that directory
as a document root. The page was therefore never rendered by MrMap; the risk it
carried was the one the alert names: anyone who opens a checked-in HTML file in
a browser runs the website of another host over unencrypted HTTP, and the file
travels with the repository into the volume the ``mapserver`` service
bind-mounts (``docker-compose.dev.yml``, reused by the prebuilt stack) and into
the scan which reads it as first-party code.

Rewriting the page to strip its scripts would have kept a 41 kB copy of a
vendor website that no user of MrMap reads. The smallest complete answer is to
stop shipping it, and to answer the one question that page did answer - where
this data came from and under what license - in a form which cannot execute:
``docker/mapserver/shapefiles/countries/ATTRIBUTION.txt`` names the dataset,
the source URL, the version (the same as the vendor's
``ne_110m_admin_0_countries.VERSION.txt``) and the public-domain license of
Natural Earth data. The shapefile set (``.shp``, ``.shx``, ``.dbf``, ``.prj``,
``.cpg``) and the version marker are untouched.

Deployment exposure after the change
####################################

None of the deleted content was reachable: no map file, settings entry, nginx
location or frontend import named it. Map data is read by ``mapserv`` through
``SHAPEPATH`` plus ``DATA``, which needs none of the deleted bytes, and the WFS
test layer of the stack answers from the remaining files (see the map-file
check below). The attribution note is plain text and is not loaded by any
component either - like the page before it, it exists for the human who
redistributes the data.

The frontend was deliberately not touched. Its ``index.html`` references
``unpkg.com`` for Leaflet and Leaflet-Geoman; the Leaflet pair carries an
``integrity`` attribute, the Geoman pair does not. Under the mapping above the
deleted page alone accounts for the seven alerts, so the query did not report
that pair - and both libraries are npm dependencies whose bundled copies are
what ``src/components/GeomanControl`` and ``react-leaflet`` actually use. Since
the alert locations were not readable, the unverified Geoman reference is left
as a candidate follow-up for a maintainer rather than changed here: dropping it
would move a runtime dependency, which is beyond the scope of this finding.

Regression
##########

``backend/tests/django/test_mapserver_shapefile_assets.py`` is a
``SimpleTestCase`` over the checked-out tree (skipped where the QA image binds
``backend/`` only), which pins:

* no HTML document beside the map files - a fresh vendor re-download dropping
  its ``README.html`` back into the directory fails, not only the file of the
  alert,
* no shipped mapserver asset with a ``<script src=`` at all,
* the layer of ``wfs_test_data.map`` still finds ``.shp``, ``.shx``, ``.dbf``
  and ``.prj`` of its ``DATA`` name inside the mounted ``SHAPEPATH`` directory,
* the attribution note names the source, the exact shipped version and the
  license, and loads nothing itself.

The first two fail on the tree before this change; the last two pin what the
deletion must not take with it.

.. GENERATED FILE -- do not edit by hand.
.. The scenarios live in frontend/e2e/features/, the step vocabulary in
.. frontend/e2e/steps/, the screen registry in frontend/e2e/support/paths.ts and
.. the capture plan in frontend/e2e/specs/docs-screenshots.spec.ts. After a change
.. to any of them run:
..     python3 scripts/docs_tutorials.py render


.. _tutorials:

=========
Tutorials
=========

These walkthroughs follow the acceptance scenarios of the browser harness
(``frontend/e2e/features/``) one for one: every indented line below is the
Gherkin text of a scenario with its named seed values filled in, and the
sentence under it is what a user does and sees for it. The routes and the
named records are the harness's own registry
(``frontend/e2e/support/paths.ts``), and the pictures are captured
from the same seeded stack by ``frontend/e2e/specs/docs-screenshots.spec.ts``
— see `Capturing the pictures`_ at the end of this page.

The named records, keywords and search terms are the deterministic content
of the acceptance seed (``frontend/e2e/acceptance_seed.py``). On an instance
of your own, read them as *a* record of that kind: substitute a title your
catalogue actually holds.

Before you start, open the application and sign in with an account that sees
the registry; the account menu of the app bar offers the record lists.


Find a record through the portal search
=======================================

The landing page carries the free-text search of the catalogue. The walkthrough below is the smoke scenario of the acceptance harness, so every line you read is a line the nightly run holds authoritative.

**The seeded dataset is found by its title**

``portal-search.feature``

When I open the search screen
    Open the search screen at ``/search``.

And I search for "Niederschlag"
    Type Niederschlag into the search field.

And I expand the results of DatasetMetadataRecord
    Expand the result group DatasetMetadataRecord.

Then I should see "Niederschlag an RBSN Stationen"
    The screen shows Niederschlag an RBSN Stationen.

And every API call of the scenario is answered below 400
    No request of the flow was refused: every API call of it answered below 400.


Open the record lists
=====================

Every registry resource is reached through the account menu and renders its records as a list. The two examples below are rows of one scenario outline of the harness: the same steps answer the service datagrid and the metadata explorer, which is why the walkthroughs read the same.

**The wms list screen lists the seeded records**

``record-lists.feature``

When I open the wms list screen
    Open the wms list screen at ``/WebMapService``.

Then the list answers with rows
    The list of that screen answers with rows.

And the list shows the record named "WMS1"
    The row WMS1 is among them — the record the acceptance stack is seeded with.

And no error alert appears
    No error alert appears.

**The dataset list screen lists the seeded records**

``record-lists.feature``

When I open the dataset list screen
    Open the dataset list screen at ``/DatasetMetadataRecord``.

Then the list answers with rows
    The list of that screen answers with rows.

And the list shows the record named "Niederschlag an RBSN Stationen"
    The row Niederschlag an RBSN Stationen is among them — the record the acceptance stack is seeded with.

And no error alert appears
    No error alert appears.


Open a record: show screen, edit dialog, map selection
======================================================

What opening a record means depends on the resource: a service has a show screen, a term is edited in a dialog, and a dataset record is selected for the coverage map. The three scenarios below are the harness's own proof of those three behaviours.

**A service record opens its show screen**

``resource-screens.feature``

When I open the list of wms
    Open the list of wms at ``/WebMapService``.

And I open the record "WMS1" of wms
    Open WMS1 through the row action the wms list offers for it.

Then I should see "WMS1"
    The screen shows WMS1.

And no error alert appears
    No error alert appears.

**A term record opens its edit dialog, identified by its own title**

``resource-screens.feature``

When I open the list of keyword
    Open the list of keyword at ``/Keyword``.

And I open the record "meteorology" of keyword
    Open meteorology through the row action the keyword list offers for it.

Then the "edit" dialog of the record "meteorology" of keyword is open
    The edit dialog of meteorology opens. Its heading names that action together with this record alone — a dialog of another record would not answer here.

And no error alert appears
    No error alert appears.

**Selecting an explorer result marks that row as the selected one**

``resource-screens.feature``

When I open the list of dataset
    Open the list of dataset at ``/DatasetMetadataRecord``.

And I open the record "Niederschlag an RBSN Stationen" of dataset
    Open Niederschlag an RBSN Stationen through the row action the dataset list offers for it.

Then the record "Niederschlag an RBSN Stationen" of dataset is selected
    The row of Niederschlag an RBSN Stationen is marked as the selected one — it is the record the coverage map draws.

And no error alert appears
    No error alert appears.


Switch the language of the screen
=================================

The catalogue is bilingual. Language is changed through the language menu of the app bar — the only path that re-renders the labels — and the scenario below asserts the label which changed.

**The language control of the app bar changes what the screen renders**

``resource-screens.feature``

When I open the list of language
    Open the list of language at ``/Language``.

Then the language control of the app bar reads english
    The language control of the app bar reads english.

And the list of language offers the "export" action
    The toolbar of the language list offers the export action.

When I switch the language to deutsch
    Open the language menu of the app bar and choose deutsch.

Then the language control of the app bar reads deutsch
    The language control of the app bar reads deutsch.

And the list of language offers the "Exportieren" action
    The toolbar of the language list offers the Exportieren action.

And no error alert appears
    No error alert appears.


Capturing the pictures
======================

A picture of this page is a committed file under
``docs/source/images/tutorials/``, recorded in ``captured.json`` beside it with
the scenario it depicts, the seed value it shows, its digest and its size.
They are produced from the acceptance stack of the harness: bring that stack
up and seed it as ``frontend/e2e/README.md`` describes, then run the camera
by hand before a docs release:

.. code-block:: console

    $ cd frontend/e2e
    $ npm run docs:screenshots
    $ npm run docs:check

A picture is only taken when its screen shows the seeded content the scenario
names and renders no error alert. A capture which differs from the published
picture is reported as ``CHANGED — review`` in the run's annotations and is
committed only after someone looked at it — whether a picture is fit for the
documentation is a judgment, not an assertion. Regenerate this page afterwards
(``python3 scripts/docs_tutorials.py render``): a published picture appears in
the walkthroughs, and ``scripts/test_docs_build.py`` refuses a page, a manifest
and a set of pictures which disagree.

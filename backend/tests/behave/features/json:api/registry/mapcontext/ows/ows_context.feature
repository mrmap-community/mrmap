@fixtures:test_keywords.json @fixtures:test_mapcontext.json @fixtures:test_wms.json
Feature: OwsContext detail view
    As an API client,
    I want to retrieve mapcontext documents according to the OGC OWS Context GeoJSON Encoding Standard,
    so that I get all information needed to initialize a map view with a hierarchy of WMS layers.

    Rule: the export answers the map context's read decision (issue #1281)
        The document is the content of the map context: its layer titles and
        hierarchy, the operation ``href``s of its rendering and selection
        services and the authors of its history. ``extras.permissions.allowed``
        decides who reads it - the break-glass superuser, a permission of a
        platform-scoped role, an explicit object grant over this very row, or
        the public grant of the anonymous viewer group (#739). Everybody else is
        answered like an absent row, because a 403 would confirm that the
        context exists.

    Rule: the upstream URLs are answered per entry to the service's readers (issue #1281)
        Within an answered document the operation ``href``s of an entry name
        the upstream service's own URLs with the layer identifier in the query,
        so they travel only with a caller the service's own view grant answers
        yes to - the same decision as the service's API detail route. Without
        it the entry is kept as a degraded entry (``properties.degraded``)
        which retains its title, folder and scales but answers no upstream URL.

    Background: Setup base url
        Given I use the endpoint http://localhost:8000/mrmap-proxy/ows/1


    Scenario: Is refused for the anonymous user
        Given I am an anonymous user
        When I send the request with GET method
        Then I expect the response status is 404
        And the answer carries no map context document

    Scenario: Is refused for a user without the view grant
        # authentication alone opens the route, but no axis of the resolution
        # rule holds for this user: no role, no object grant, no publicity
        Given a user "ows-no-view" without any service permissions exists
        Given I am logged in as ows-no-view with password ows-no-view
        When I send the request with GET method
        Then I expect the response status is 404
        And the answer carries no map context document

    Scenario: Is retrieved by the holder of the view grant
        # the context grant answers the document; the entry which binds a
        # service is degraded, because the service's own view grant is asked
        # over the service and this actor does not hold it
        Given a user "ows-member" without any service permissions exists
        Given the user "ows-member" is member of a group granted the map context
        Given I am logged in as ows-member with password ows-member
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json has an attribute "properties.lang" with value "en"
        And I expect that response json has an attribute "properties.subtitle" with value "MapContext1"
        And I expect that response json has an attribute "features.[0].properties.folder" with value "/0"
        And I expect that response json has an attribute "features.[1].properties.folder" with value "/0/0"
        And I expect that response json has an attribute "features.[0].properties.degraded" with value "access"
        And I expect that response json does not have an attribute "features.[0].properties.offerings"

    Scenario: Answers the operation hrefs to the holder of the service grant
        Given a user "ows-service-reader" without any service permissions exists
        Given the user "ows-service-reader" is member of a group granted the map context
        Given the user "ows-service-reader" is member of a group granted the view on the export's WMS
        Given I am logged in as ows-service-reader with password ows-service-reader
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json does not have an attribute "features.[0].properties.degraded"
        And I expect that response json has an attribute "features.[0].properties.offerings.[0].code" with value "http://www.opengis.net/spec/owc-geojson/1.0/req/wms"
        And I expect that response json has an attribute "features.[0].properties.offerings.[0].operations.[0].code" with value "GetMap"

    Scenario: Is refused again once the view grant is revoked
        # grant, read, revoke, read: the answer follows the grant immediately
        Given a user "ows-revoked" without any service permissions exists
        Given the user "ows-revoked" is member of a group granted the map context
        Given I am logged in as ows-revoked with password ows-revoked
        When I send the request with GET method
        Then I expect the response status is 200
        And the group grant of the map context is revoked
        When I send the request with GET method
        Then I expect the response status is 404
        And the answer carries no map context document

    Scenario: Is retrieved by the anonymous user once the map context is public
        Given the map context is public
        And I am an anonymous user
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json has an attribute "properties.subtitle" with value "MapContext1"
        And I expect that response json has an attribute "features.[0].properties.folder" with value "/0"
        And the map context is not public anymore
        # revoke and re-request: the publicity taken back stops answering, and
        # the refusal carries nothing of the document the public read got
        When I send the request with GET method
        Then I expect the response status is 404
        And the answer carries no map context document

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
        Given a user "ows-member" without any service permissions exists
        Given the user "ows-member" is member of a group granted the map context
        Given I am logged in as ows-member with password ows-member
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json has an attribute "properties.lang" with value "en"
        And I expect that response json has an attribute "properties.subtitle" with value "MapContext1"
        And I expect that response json has an attribute "features.[0].properties.folder" with value "/0"
        And I expect that response json has an attribute "features.[1].properties.folder" with value "/0/0"
        And I expect that response json has an attribute "features.[0].properties.offerings.[0].code" with value "http://www.opengis.net/spec/owc-geojson/1.0/req/wms"

    Scenario: Is retrieved by the anonymous user once the map context is public
        Given the map context is public
        And I am an anonymous user
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json has an attribute "properties.subtitle" with value "MapContext1"
        And I expect that response json has an attribute "features.[0].properties.folder" with value "/0"
        And the map context is not public anymore

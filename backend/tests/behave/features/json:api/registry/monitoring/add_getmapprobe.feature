@fixtures:test_wms.json @fixtures:test_keywords.json @fixtures:test_monitoring.json
Feature: GetMapProbe Add Endpoint
    As a curator using the assisted monitoring setup,
    I want to save proposed probe configurations of a service,
    so that a setting gets its probes and the same one is never stored twice.

    Background: Setup baseurl and content type
        Given I use the endpoint http://localhost:8000/api/registry/monitoring/wms-monitoring-get-map-probes
        Given I set the content type of the request to application/vnd.api+json

    # The assisted setup proposes existing probe configurations which the
    # curator selects (#743). The setting of the fixture owns the layers of
    # the proposals, so a selected proposal is saved as it is.
    Scenario: Can add a proposed probe as authenticated user
        Given I am logged in as User1 with password User1
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 512,
                        "width": 512
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "226e655b-b6cd-48a4-95e2-8bfe1c933790",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 201
        And I expect that response json has an attribute "data.attributes.height" with value "512"

    # Reopening the dialog or an impatient double click posts the same
    # proposal twice; the second answer refuses it instead of storing a
    # second identical probe.
    Scenario: Does not add a probe which the same proposal saved before
        Given I am logged in as User1 with password User1
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 256,
                        "width": 256
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "226e655b-b6cd-48a4-95e2-8bfe1c933790",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 201
        When I send the request with POST method
        Then I expect the response status is 400
        And I expect that response json has an attribute "errors.[0].code" with value "duplicate_probe"

    # Probes of the same layer which differ in a parameter are different
    # requests and stay possible.
    Scenario: Can add a probe which differs in its parameters
        Given I am logged in as User1 with password User1
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 256,
                        "width": 512
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "16b93d90-6e2e-497a-b26d-cadbe60ab76e",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 201
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 512,
                        "width": 512
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "16b93d90-6e2e-497a-b26d-cadbe60ab76e",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 201

    # The frontend only offers layers of the monitored service, but the API
    # must answer this itself: a layer of another service is refused.
    Scenario: Does not add a probe which asks a layer of another service
        Given I am logged in as User1 with password User1
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 256,
                        "width": 256
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "05977f90-3bd9-4017-95e1-5252735d213f",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 400
        And I expect that response json has an attribute "errors.[0].code" with value "invalid"
        And I expect that response json has an attribute "errors.[0].source.pointer" with value "/data/relationships/layers"

    # Saving proposals configures what shall be checked; enabling the
    # periodic task is a separate decision of the curator (#743). The
    # scenario switches the schedule of the fixture setting off first and
    # asserts that answer, so a save which silently switched it back on
    # would fail the last assertions.
    Scenario: Does not enable the schedule of the setting it saves into
        Given I am logged in as User1 with password User1
        Given I use the endpoint http://localhost:8000/api/registry/monitoring/wms-monitoring-settings/1
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "WebMapServiceMonitoringSetting",
                    "id": 1,
                    "attributes": {
                        "enabled": false
                    }
                }
            }
            """
        When I send the request with PATCH method
        Then I expect the response status is 200
        And I expect that response json has an attribute "data.attributes.enabled" with value "false"
        Given I use the endpoint http://localhost:8000/api/registry/monitoring/wms-monitoring-get-map-probes
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 480,
                        "width": 640
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "16b93d90-6e2e-497a-b26d-cadbe60ab76e",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 201
        Given I use the endpoint http://localhost:8000/api/registry/monitoring/wms-monitoring-settings/1
        When I send the request with GET method
        Then I expect the response status is 200
        And I expect that response json has an attribute "data.attributes.enabled" with value "false"

    Scenario: Can't add as anonymous user
        Given I am an anonymous user
        Given I set the request payload to:
            """
            {
                "data": {
                    "type": "GetMapProbe",
                    "attributes": {
                        "height": 480,
                        "width": 640
                    },
                    "relationships": {
                        "setting": {
                            "data": {
                                "id": "1",
                                "type": "WebMapServiceMonitoringSetting"
                            }
                        },
                        "layers": {
                            "data": [
                                {
                                    "id": "226e655b-b6cd-48a4-95e2-8bfe1c933790",
                                    "type": "Layer"
                                }
                            ]
                        }
                    }
                }
            }
            """
        When I send the request with POST method
        Then I expect the response status is 403
        And I expect that response json has an attribute "errors.[0].code" with value "not_authenticated"

"""The JSON:API request parser of the API.

The parser the dependency ships dereferences a malformed write body instead of
refusing it; see `JSONParser` below. Everything else about the document is left
to the dependency.
"""

from rest_framework.exceptions import ParseError
from rest_framework_json_api.parsers import JSONParser as BaseJSONParser


class JSONParser(BaseJSONParser):
    """Refuses a malformed relationship member with 400 instead of crashing.

    The dependency's ``parse_relationships`` reads every member of the
    ``relationships`` object with ``field_data.get("data")`` without checking
    that the member is an object. A body like
    ``{"data": {"relationships": {"service": null}}}`` therefore raises
    ``AttributeError: 'NoneType' object has no attribute 'get'`` while the
    request body is parsed - before any serializer validation runs. DRF wraps
    that into ``WrappedAttributeError`` and re-raises it unhandled, which is the
    HTML 500 and the traceback per request #1864 reports, while every
    neighbouring malformed shape of the same document is answered with a proper
    400 ``ParseError``.

    [JSON:API] requires each relationship member to be a relationship object
    carrying at least one of ``data``, ``links`` or ``meta``, so a member which
    is not an object is client input error and belongs in the 400 the parser
    already answers for its neighbours. The spec-valid empty to-one relationship
    (``{"service": {"data": null}}``) is an object and reaches the serializer
    validation exactly as before.

    .. [JSON:API] https://jsonapi.org/format/#document-resource-object-relationships
    """

    @staticmethod
    def parse_relationships(data):
        # the same normalization the inherited method applies, so a falsy
        # member stays the "no relationships" document it always was
        relationships = data.get("relationships") or dict()
        if not isinstance(relationships, dict):
            raise ParseError(
                "Received relationships is not a valid JSON:API Relationships Object"
            )
        for field_name, field_data in relationships.items():
            if not isinstance(field_data, dict):
                raise ParseError(
                    "Received relationship %s is not a valid JSON:API "
                    "Relationship Object" % (field_name,)
                )
        return BaseJSONParser.parse_relationships(data)

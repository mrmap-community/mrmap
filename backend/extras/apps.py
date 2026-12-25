from django.apps import AppConfig


class MainConfig(AppConfig):
    name = "extras"

    def ready(self):
        # temporary performance patch for JSON:API serialization, see
        # extras/jsonapi_caching.py and mrmap-community/mrmap#2289
        from extras import jsonapi_caching

        jsonapi_caching.apply()

"""Keep ad-hoc test models out of the global app registry.

A test module sometimes needs a concrete subclass of a real model in order to
give a field a value the abstract base does not accept -- a ``Probe`` has no
``layers`` or ``feature_types`` because those belong to the concrete monitor-
ing subclasses. Defining such a subclass with the real app label registers it
in Django's app registry for the whole process. It never belongs to the mi-
gration graph, so the migration autodetector reports it as a pending
``CreateModel``: any test which inspects the detected operations of the app,
like the migration detection tests, sees phantom operations from whichever
test modules unittest happened to import first.

Django has no public counter part to ``apps.register_model``; unregistering a
model means removing it from the two registries the app registry keeps and
invalidating its related-objects cache, which is what these helpers do. Test
modules unregister their subclasses right after defining them, so plain im-
porting the module -- which is all unittest discovery does -- leaves no trace,
and register the models again for the duration of each test class.
"""
from django.apps import apps


def register_model(model):
    """Register an ad-hoc test model and return it, so it can be used directly.

    Django only warns about re-registration within the same module, but that
    silently hides the first class under the same name; in tests an already
    registered model of the same name and module is a leftover of an earlier
    import and must not be reused.
    """
    registered = apps.all_models.get(model._meta.app_label, {}).get(model._meta.model_name)
    if registered is not None and registered.__module__ == model.__module__:
        raise RuntimeError(
            f"{model.__qualname__} is registered as {model._meta.app_label}."
            f"{model._meta.model_name}; unregister the leftover first"
        )
    apps.register_model(model._meta.app_label, model)
    return model


def unregister_model(model):
    """Remove a model from the app registry, the counter part of registration.

    Idempotent: a model which is not registered is ignored, so tear down may
    unconditionally clean up what several set ups tried to register.
    """
    app_label = model._meta.app_label
    model_name = model._meta.model_name
    registered = apps.all_models.get(app_label, {}).get(model_name)
    if registered is None:
        return
    app_config = apps.get_app_config(app_label)
    del apps.all_models[app_label][model_name]
    app_config.models.pop(model_name, None)
    apps.clear_cache()

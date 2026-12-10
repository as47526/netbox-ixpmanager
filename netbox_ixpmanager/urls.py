from importlib import import_module

from django.urls import include, path
from utilities.urls import get_model_urls

import_module(f"{__package__}.views")  # registers the model views before the URLs are built

APP = "netbox_ixpmanager"
urlpatterns = []
for prefix, model in (
    ("instances", "ixpmanagerinstance"),
    ("infrastructures", "infrastructure"),
    ("peering-lans", "peeringlan"),
    ("switches", "switch"),
    ("switch-ports", "switchport"),
    ("members", "member"),
    ("connections", "memberconnection"),
    ("contacts", "membercontact"),
    ("tag-mappings", "tagmapping"),
    ("member-type-mappings", "membertypemapping"),
    ("drift-findings", "driftfinding"),
):
    urlpatterns += [
        path(f"{prefix}/", include(get_model_urls(APP, model, detail=False))),
        path(f"{prefix}/<int:pk>/", include(get_model_urls(APP, model))),
    ]

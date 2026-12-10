from netbox.api.routers import NetBoxRouter

from . import views

router = NetBoxRouter()
router.register("instances", views.IXPManagerInstanceViewSet)
router.register("infrastructures", views.InfrastructureViewSet)
router.register("peering-lans", views.PeeringLANViewSet)
router.register("switches", views.SwitchViewSet)
router.register("switch-ports", views.SwitchPortViewSet)
router.register("members", views.MemberViewSet)
router.register("connections", views.MemberConnectionViewSet)
router.register("contacts", views.MemberContactViewSet)
router.register("tag-mappings", views.TagMappingViewSet)
router.register("member-type-mappings", views.MemberTypeMappingViewSet)
router.register("drift-findings", views.DriftFindingViewSet)
urlpatterns = router.urls

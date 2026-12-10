from django.utils.translation import gettext_lazy as _
from netbox.plugins import PluginMenu, PluginMenuButton, PluginMenuItem

P = "plugins:netbox_ixpmanager"


def _item(model, text, add=False):
    buttons = ()
    if add:
        buttons = (PluginMenuButton(
            link=f"{P}:{model}_add", title=_("Add"), icon_class="mdi mdi-plus-thick",
            permissions=[f"netbox_ixpmanager.add_{model}"],
        ),)
    return PluginMenuItem(
        link=f"{P}:{model}_list", link_text=text, permissions=[f"netbox_ixpmanager.view_{model}"], buttons=buttons
    )


menu = PluginMenu(
    label=_("IXP Manager"),
    icon_class="mdi mdi-lan-connect",
    groups=(
        (_("IXP Manager"), (
            _item("ixpmanagerinstance", _("Instances"), add=True),
            _item("tagmapping", _("Tag mappings"), add=True),
            _item("membertypemapping", _("Member type mappings"), add=True),
        )),
        (_("Exchange"), (
            _item("infrastructure", _("Infrastructures")),
            _item("peeringlan", _("Peering LANs")),
            _item("switch", _("Switches")),
            _item("switchport", _("Switch ports")),
        )),
        (_("Members"), (
            _item("member", _("Members")),
            _item("memberconnection", _("Connections")),
            _item("membercontact", _("Contacts")),
        )),
        (_("Drift"), (
            _item("driftfinding", _("Drift findings")),
        )),
    ),
)

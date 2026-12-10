from django.utils.translation import gettext_lazy as _
from utilities.choices import ChoiceSet


class AccessLevelChoices(ChoiceSet):
    """What the API key of an instance may read (IXPManagerClient.access_level())."""

    PUBLIC = "public"
    USER = "user"
    SUPERUSER = "superuser"

    CHOICES = [
        (PUBLIC, _("Public (no key)"), "gray"),
        (USER, _("User"), "blue"),
        (SUPERUSER, _("Superuser"), "green"),
    ]


class SyncStatusChoices(ChoiceSet):
    """State of an object written by the sync."""

    ACTIVE = "active"
    REMOVED = "removed"

    CHOICES = [
        (ACTIVE, _("Active"), "green"),
        (REMOVED, _("Removed in IXP Manager"), "red"),
    ]


class ContactSourceChoices(ChoiceSet):
    """Where a contact comes from: the role addresses of the IX-F export, or a user account (superuser key)."""

    EXPORT = "export"
    USER = "user"

    CHOICES = [
        (EXPORT, _("Role address (IX-F export)"), "blue"),
        (USER, _("IXP Manager user"), "purple"),
    ]


class ContactsSettingChoices(ChoiceSet):
    """Plugin setting contacts: which contacts the sync keeps."""

    NONE = "none"
    ROLES = "roles"
    ALL = "all"

    CHOICES = [
        (NONE, _("None")),
        (ROLES, _("Role addresses")),
        (ALL, _("Role addresses and users")),
    ]


class DriftSeverityChoices(ChoiceSet):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    CHOICES = [
        (INFO, _("Info"), "cyan"),
        (LOW, _("Low"), "blue"),
        (MEDIUM, _("Medium"), "orange"),
        (HIGH, _("High"), "red"),
    ]


class DriftStatusChoices(ChoiceSet):
    """open: seen in the last run; acknowledged: seen, and a user knows; resolved: no longer seen."""

    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"

    CHOICES = [
        (OPEN, _("Open"), "red"),
        (ACKNOWLEDGED, _("Acknowledged"), "blue"),
        (RESOLVED, _("Resolved"), "green"),
    ]


class DriftKindChoices(ChoiceSet):
    """What a drift finding is about (drift.py has the checks)."""

    ACCESS_LIMITED = "access_limited"
    SWITCH_NOT_MAPPED = "switch_not_mapped"
    SWITCH_NOT_MAPPED_ON_PURPOSE = "switch_not_mapped_on_purpose"
    INTERFACE_OTHER_DEVICE = "interface_other_device"
    INTERFACE_DISABLED = "interface_disabled"
    INTERFACE_NOT_CABLED = "interface_not_cabled"
    SPEED_MISMATCH = "speed_mismatch"
    VID_MISMATCH = "vid_mismatch"
    PREFIX_MISMATCH = "prefix_mismatch"
    ADDRESS_MISMATCH = "address_mismatch"
    ADDRESS_NOT_IN_IXPM = "address_not_in_ixpm"
    CIRCUIT_SPEED_MISMATCH = "circuit_speed_mismatch"
    REMOVED_BUT_MAPPED = "removed_but_mapped"
    MAC_MISMATCH = "mac_mismatch"
    PTR_MISMATCH = "ptr_mismatch"
    PTR_NOT_IN_IXPM = "ptr_not_in_ixpm"
    BGP_ASN_MISMATCH = "bgp_asn_mismatch"
    BGP_PEER_NOT_IN_IXPM = "bgp_peer_not_in_ixpm"

    CHOICES = [
        (ACCESS_LIMITED, _("Access level below superuser")),
        (SWITCH_NOT_MAPPED, _("Switch without NetBox device")),
        (SWITCH_NOT_MAPPED_ON_PURPOSE, _("Switch not mapped on purpose")),
        (INTERFACE_OTHER_DEVICE, _("Interface on another device")),
        (INTERFACE_DISABLED, _("Interface disabled")),
        (INTERFACE_NOT_CABLED, _("Interface without cable")),
        (SPEED_MISMATCH, _("Port speed differs")),
        (VID_MISMATCH, _("VID differs")),
        (PREFIX_MISMATCH, _("Prefix differs")),
        (ADDRESS_MISMATCH, _("Address differs")),
        (ADDRESS_NOT_IN_IXPM, _("Address unknown to IXP Manager")),
        (CIRCUIT_SPEED_MISMATCH, _("Circuit commit rate differs")),
        (REMOVED_BUT_MAPPED, _("Removed in IXP Manager, still mapped")),
        (MAC_MISMATCH, _("MAC address not on the interface")),
        (PTR_MISMATCH, _("Reverse DNS differs")),
        (PTR_NOT_IN_IXPM, _("PTR record without hostname in IXP Manager")),
        (BGP_ASN_MISMATCH, _("BGP session to another AS")),
        (BGP_PEER_NOT_IN_IXPM, _("BGP session to an address unknown to IXP Manager")),
    ]

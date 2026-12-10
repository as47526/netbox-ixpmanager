"""Plugin models. IXPManagerInstance is configured by hand; every other model is written by the sync only."""

import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey, GenericForeignKeyDescriptor
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from ipam.fields import ASNField, IPNetworkField
from netbox.models import NetBoxModel, PrimaryModel
from netbox.models.features import JobsMixin
from netbox.plugins import get_plugin_config

from .choices import (
    AccessLevelChoices,
    ContactSourceChoices,
    ContactsSettingChoices,
    DriftKindChoices,
    DriftSeverityChoices,
    DriftStatusChoices,
    SyncStatusChoices,
)
from .client import IXPManagerClient, IXPManagerError

__all__ = (
    "IXPManagerInstance",
    "Infrastructure",
    "Member",
    "MemberConnection",
    "MemberContact",
    "MemberTypeMapping",
    "PeeringLAN",
    "Switch",
    "SwitchPort",
    "TagMapping",
)

PLUGIN = "netbox_ixpmanager"


def _url_identity(url):
    """Scheme, host, port and path of a base URL, compared without case (host) and trailing slash."""
    parts = urlsplit(str(url or "").strip())
    return parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/")

FACILITY = re.compile(r"(?:^|/fac/)(\d+)/?$")
KEY_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
MAX_KEY_FILE = 4096


class IXPManagerInstance(JobsMixin, PrimaryModel):
    """One IXP Manager installation, read through its API."""

    name = models.CharField(verbose_name=_("name"), max_length=100, unique=True)
    base_url = models.URLField(verbose_name=_("base URL"), max_length=200, help_text=_("For example https://manager.example.net"))
    api_key_file = models.CharField(
        verbose_name=_("API key file"),
        max_length=100,
        blank=True,
        help_text=_(
            "File name in the plugin's key directory (setting api_key_dir), bound to this base URL in the setting "
            "api_key_urls; empty: public view without a key"
        ),
    )
    verify_tls = models.BooleanField(verbose_name=_("verify TLS"), default=True)
    tenant = models.ForeignKey(
        to="tenancy.Tenant", on_delete=models.PROTECT, related_name="+", blank=True, null=True,
        help_text=_("Tenant of the IX"),
    )
    sync_enabled = models.BooleanField(verbose_name=_("periodic sync"), default=True)
    sync_interval = models.PositiveIntegerField(
        verbose_name=_("sync interval"), default=60, validators=[MinValueValidator(5)], help_text=_("Minutes")
    )
    access_level = models.CharField(
        verbose_name=_("access level"), max_length=20, choices=AccessLevelChoices, blank=True, editable=False
    )
    last_synced = models.DateTimeField(verbose_name=_("last synced"), blank=True, null=True, editable=False)
    # the mappers may create NetBox objects only where these are switched on; a user still confirms each one
    create_tenants = models.BooleanField(verbose_name=_("create tenants"), default=False)
    create_asns = models.BooleanField(verbose_name=_("create ASNs"), default=False)
    asn_rir = models.ForeignKey(
        to="ipam.RIR", on_delete=models.PROTECT, related_name="+", blank=True, null=True,
        verbose_name=_("RIR for new ASNs"),
    )
    create_ip_addresses = models.BooleanField(verbose_name=_("create IP addresses"), default=False)
    create_circuits = models.BooleanField(verbose_name=_("create circuits"), default=False)
    circuit_provider = models.ForeignKey(
        to="circuits.Provider", on_delete=models.PROTECT, related_name="+", blank=True, null=True,
        verbose_name=_("circuit provider"), help_text=_("Provider of the member circuits (the IX)"),
    )
    circuit_type = models.ForeignKey(
        to="circuits.CircuitType", on_delete=models.PROTECT, related_name="+", blank=True, null=True,
        verbose_name=_("circuit type"),
    )
    create_contacts = models.BooleanField(verbose_name=_("create contacts"), default=False)
    contact_role = models.ForeignKey(
        to="tenancy.ContactRole", on_delete=models.PROTECT, related_name="+", blank=True, null=True,
        verbose_name=_("contact role"), help_text=_("Role of new contacts at the tenant of their member"),
    )

    clone_fields = (
        "verify_tls", "tenant", "sync_enabled", "sync_interval", "create_tenants", "create_asns", "asn_rir",
        "create_ip_addresses", "create_circuits", "circuit_provider", "circuit_type", "create_contacts", "contact_role",
    )

    class Meta:
        ordering = ("name",)
        # NetBox offers custom actions from Meta.permissions in the object permission form
        permissions = (("sync", "Sync from IXP Manager"),)
        verbose_name = _("IXP Manager instance")
        verbose_name_plural = _("IXP Manager instances")

    def __str__(self):
        return self.name

    def get_access_level_color(self):
        return AccessLevelChoices.colors.get(self.access_level)

    def clean(self):
        super().clean()
        if not re.fullmatch(r"https?://[^/?#\s]+(/[^?#\s]*)?", self.base_url or ""):
            raise ValidationError({"base_url": _("Use http(s)://host[/path] without query or fragment.")})
        if self.api_key_file and not KEY_FILE_NAME.fullmatch(self.api_key_file):
            raise ValidationError({"api_key_file": _("A plain file name (letters, digits, . _ -), no path.")})
        if error := self.key_binding_error():
            raise ValidationError({"api_key_file": error})
        if self.create_asns and not self.asn_rir:
            raise ValidationError({"asn_rir": _("Creating ASNs needs the RIR for them.")})
        if self.create_circuits and not (self.circuit_provider and self.circuit_type):
            raise ValidationError({"circuit_provider": _("Creating circuits needs a provider and a circuit type.")})
        if self.create_contacts and not self.contact_role:
            raise ValidationError({"contact_role": _("Creating contacts needs the role for their assignment.")})

    @property
    def contacts_setting(self):
        """Plugin setting contacts: none, roles or all."""
        value = get_plugin_config(PLUGIN, "contacts")
        return value if value in ContactsSettingChoices.values() else ContactsSettingChoices.NONE

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        transaction.on_commit(self.schedule_sync)

    def schedule_sync(self):
        """One chain of periodic sync jobs while sync is enabled, none otherwise. Waiting jobs that do not fit are
        deleted; a running job is never touched: it ends its chain itself when the instance changed (SyncJob)."""
        from core.choices import JobStatusChoices as J

        from .jobs import SyncJob

        periodic = SyncJob.get_jobs(self).filter(interval__isnull=False)
        waiting = periodic.filter(status__in=(J.STATUS_PENDING, J.STATUS_SCHEDULED))
        keep = waiting.filter(interval=self.sync_interval).order_by("scheduled", "pk").first() if self.sync_enabled else None
        for job in waiting.exclude(pk=keep.pk if keep else None):
            job.delete()
        running = periodic.filter(status=J.STATUS_RUNNING, interval=self.sync_interval).exists()
        if self.sync_enabled and keep is None and not running:
            SyncJob.enqueue(instance=self, interval=self.sync_interval)  # a new, re-enabled or changed one syncs now

    def key_binding_error(self):
        """Why the key file may not be used with this base URL, or None. The setting api_key_urls binds every key
        file to the one IXP Manager it belongs to, so a user who may edit instances cannot send a key elsewhere."""
        if not self.api_key_file:
            return None
        urls = get_plugin_config(PLUGIN, "api_key_urls")
        bound = urls.get(self.api_key_file) if isinstance(urls, dict) else None
        if not bound:
            return _("The key file {name} is not bound to a base URL: add it to the plugin setting api_key_urls.").format(
                name=self.api_key_file)
        if _url_identity(bound) != _url_identity(self.base_url):
            return _("The key file {name} may only be used with {url}.").format(name=self.api_key_file, url=bound)
        return None

    def read_api_key(self):
        """The key from api_key_dir/api_key_file, or None for the public view. Never logged or shown."""
        if not self.api_key_file:
            return None
        if not KEY_FILE_NAME.fullmatch(self.api_key_file):
            raise IXPManagerError(f"{self}: invalid API key file name")
        if error := self.key_binding_error():
            raise IXPManagerError(f"{self}: {error}")
        path = Path(get_plugin_config(PLUGIN, "api_key_dir")) / self.api_key_file
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_KEY_FILE + 1)
        except OSError as exc:
            raise IXPManagerError(f"{self}: API key file {path}: {exc.strerror}") from None
        try:
            key = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            raise IXPManagerError(f"{self}: API key file {path} is not ASCII") from None
        if len(raw) > MAX_KEY_FILE or not key or any(c.isspace() or ord(c) < 32 for c in key):
            raise IXPManagerError(f"{self}: API key file {path} must hold the key alone on one line")
        return key

    def get_client(self):
        return IXPManagerClient(
            self.base_url, self.read_api_key(), timeout=get_plugin_config(PLUGIN, "http_timeout"), verify=self.verify_tls,
            proxies=getattr(settings, "HTTP_PROXIES", None),
        )


class SyncedModel(NetBoxModel):
    """Base for objects written by the sync: removed in IXP Manager means status removed, never deleted."""

    status = models.CharField(
        verbose_name=_("status"), max_length=20, choices=SyncStatusChoices, default=SyncStatusChoices.ACTIVE
    )

    class Meta:
        abstract = True

    def get_status_color(self):
        return SyncStatusChoices.colors.get(self.status)


class Infrastructure(SyncedModel):
    """An IXP (ixp_list entry) of an instance."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="infrastructures")
    ixp_id = models.PositiveIntegerField(verbose_name=_("IXP ID"), help_text=_("ixp_id in the IX-F export"))
    ixf_id = models.PositiveIntegerField(verbose_name=_("IX-F ID"), blank=True, null=True)
    shortname = models.CharField(verbose_name=_("short name"), max_length=100)
    name = models.CharField(verbose_name=_("name"), max_length=255, blank=True)
    country = models.CharField(verbose_name=_("country"), max_length=2, blank=True)
    peeringdb_id = models.PositiveIntegerField(verbose_name=_("PeeringDB ID"), blank=True, null=True)

    class Meta:
        ordering = ("instance", "shortname")
        constraints = (
            models.UniqueConstraint(fields=("instance", "ixp_id"), name="%(app_label)s_%(class)s_unique_ixp"),
        )
        verbose_name = _("infrastructure")
        verbose_name_plural = _("infrastructures")

    def __str__(self):
        return self.shortname


class PeeringLAN(SyncedModel):
    """A VLAN of an infrastructure with its prefixes. netbox_vlan and the NetBox prefixes are set by a user."""

    infrastructure = models.ForeignKey(to=Infrastructure, on_delete=models.CASCADE, related_name="peering_lans")
    vlan_id = models.PositiveIntegerField(
        verbose_name=_("IX-F VLAN ID"), help_text=_("IXP Manager's database id of the VLAN, as the IX-F export names it")
    )
    vid = models.PositiveSmallIntegerField(
        verbose_name=_("VID"), blank=True, null=True,
        help_text=_("802.1Q VLAN ID on the switches, from the provisioner (superuser key)"),
    )
    name = models.CharField(verbose_name=_("name"), max_length=255, blank=True)
    ipv4_prefix = IPNetworkField(verbose_name=_("IPv4 prefix"), blank=True, null=True)
    ipv6_prefix = IPNetworkField(verbose_name=_("IPv6 prefix"), blank=True, null=True)
    hostnames_read = models.BooleanField(
        verbose_name=_("hostnames read"), default=False,
        help_text=_("The reverse DNS hostnames of the connections were read (superuser key); the DNS checks need it"),
    )
    netbox_vlan = models.ForeignKey(
        to="ipam.VLAN", on_delete=models.SET_NULL, related_name="+", blank=True, null=True, verbose_name=_("VLAN")
    )
    ipv4_netbox_prefix = models.ForeignKey(
        to="ipam.Prefix", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("IPv4 prefix object"),
    )
    ipv6_netbox_prefix = models.ForeignKey(
        to="ipam.Prefix", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("IPv6 prefix object"),
    )

    class Meta:
        ordering = ("infrastructure", "vlan_id")
        constraints = (
            models.UniqueConstraint(fields=("infrastructure", "vlan_id"), name="%(app_label)s_%(class)s_unique_vlan"),
        )
        verbose_name = _("peering LAN")
        verbose_name_plural = _("peering LANs")

    def __str__(self):
        return self.name or f"{self.infrastructure} VLAN {self.vlan_id}"


class Switch(SyncedModel):
    """A switch as IXP Manager knows it (switch list of the IX-F export). device is set by a user, never by the sync."""

    infrastructure = models.ForeignKey(to=Infrastructure, on_delete=models.CASCADE, related_name="switches")
    switch_id = models.PositiveIntegerField(verbose_name=_("switch ID"), help_text=_("Switch id in IXP Manager"))
    name = models.CharField(verbose_name=_("name"), max_length=255)
    colo = models.CharField(verbose_name=_("colocation"), max_length=255, blank=True)
    city = models.CharField(verbose_name=_("city"), max_length=100, blank=True)
    manufacturer = models.CharField(verbose_name=_("manufacturer"), max_length=100, blank=True)
    model = models.CharField(verbose_name=_("model"), max_length=100, blank=True)
    software = models.CharField(verbose_name=_("software"), max_length=100, blank=True)
    pdb_facility_id = models.PositiveIntegerField(verbose_name=_("PeeringDB facility"), blank=True, null=True)
    # switch details, read with a superuser key only
    hostname = models.CharField(verbose_name=_("hostname"), max_length=255, blank=True)
    management_ip = models.GenericIPAddressField(verbose_name=_("management IP"), blank=True, null=True)
    last_polled = models.DateTimeField(
        verbose_name=_("last polled"), blank=True, null=True, help_text=_("Last SNMP poll by IXP Manager")
    )
    device = models.ForeignKey(
        to="dcim.Device", on_delete=models.SET_NULL, related_name="+", blank=True, null=True, verbose_name=_("device")
    )
    mapping_ignored = models.BooleanField(
        verbose_name=_("not mapped"), default=False,
        help_text=_("Leave this switch without a device, for example a virtual switch"),
    )

    class Meta:
        ordering = ("infrastructure", "name")
        constraints = (
            models.UniqueConstraint(fields=("infrastructure", "switch_id"), name="%(app_label)s_%(class)s_unique_switch"),
        )
        verbose_name = _("switch")
        verbose_name_plural = _("switches")

    def __str__(self):
        return self.name

    @property
    def site(self):
        """The site whose PeeringDB facility field (setting site_peeringdb_field) names this switch's facility."""
        return sites_by_facility().get(self.pdb_facility_id) if self.pdb_facility_id else None


def sites_by_facility():
    """{PeeringDB facility id: site} from the custom field named by site_peeringdb_field; ambiguous ids are left out."""
    from dcim.models import Site

    field = get_plugin_config(PLUGIN, "site_peeringdb_field")
    if not field:
        return {}
    found: dict[int, list] = {}
    for site in Site.objects.filter(**{f"custom_field_data__{field}__isnull": False}):
        match = FACILITY.search(str(site.custom_field_data.get(field) or "").strip())
        if match:
            found.setdefault(int(match.group(1)), []).append(site)
    return {fac: sites[0] for fac, sites in found.items() if len(sites) == 1}


class Member(SyncedModel):
    """A member (customer) of an instance.

    The IX-F export has no member id, and one ASN can appear more than once (IXP Manager exports the IX's own
    services, such as route servers and collectors, as separate members with the IX's ASN). The identity is
    therefore ASN plus name; the sync treats a changed name as a rename while the ASN occurs only once.
    tenant and netbox_asn are set by a user, never by the sync."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="members")
    asn = ASNField(verbose_name=_("ASN"))
    name = models.CharField(verbose_name=_("name"), max_length=255, blank=True)
    member_type = models.CharField(verbose_name=_("member type"), max_length=50, blank=True)
    peering_policy = models.CharField(verbose_name=_("peering policy"), max_length=50, blank=True)
    website = models.CharField(verbose_name=_("website"), max_length=500, blank=True)
    member_since = models.DateTimeField(verbose_name=_("member since"), blank=True, null=True)
    # from the export's ixp_manager block, which only a key gets; empty means unknown
    in_manrs = models.BooleanField(verbose_name=_("MANRS"), blank=True, null=True)
    is_reseller = models.BooleanField(verbose_name=_("reseller"), blank=True, null=True)
    is_resold = models.BooleanField(verbose_name=_("resold"), blank=True, null=True)
    ixpm_tags = models.JSONField(
        verbose_name=_("IXP Manager tags"), default=dict, blank=True,
        help_text=_("Tag name and display name in IXP Manager (not NetBox tags)"),
    )
    customer_id = models.PositiveIntegerField(
        verbose_name=_("customer ID"), blank=True, null=True,
        help_text=_("Customer id in IXP Manager, learned from the switch ports (superuser key)"),
    )
    tenant = models.ForeignKey(
        to="tenancy.Tenant", on_delete=models.SET_NULL, related_name="+", blank=True, null=True, verbose_name=_("tenant")
    )
    netbox_asn = models.ForeignKey(
        to="ipam.ASN", on_delete=models.SET_NULL, related_name="+", blank=True, null=True, verbose_name=_("ASN object")
    )

    class Meta:
        ordering = ("instance", "asn")
        constraints = (
            models.UniqueConstraint(fields=("instance", "asn", "name"), name="%(app_label)s_%(class)s_unique_asn_name"),
        )
        verbose_name = _("member")
        verbose_name_plural = _("members")

    def __str__(self):
        return f"AS{self.asn} {self.name}".strip()


class MemberConnection(SyncedModel):
    """One member attachment to a peering LAN: addresses, route server use, MACs and the ports behind it.
    circuit and the NetBox addresses are set by a user.

    The export lists switch and speed per port; they become the switches, the number of ports, the speed of one
    port (where all ports agree) and the sum. Speeds are in Kbps like the speeds in NetBox."""

    member = models.ForeignKey(to=Member, on_delete=models.CASCADE, related_name="connections")
    peering_lan = models.ForeignKey(to=PeeringLAN, on_delete=models.CASCADE, related_name="connections")
    key = models.CharField(
        verbose_name=_("key"), max_length=100, editable=False, help_text=_("Identity within the peering LAN, from the addresses")
    )
    state = models.CharField(verbose_name=_("state"), max_length=50, blank=True)
    ipv4_address = models.GenericIPAddressField(verbose_name=_("IPv4 address"), protocol="IPv4", blank=True, null=True)
    ipv6_address = models.GenericIPAddressField(verbose_name=_("IPv6 address"), protocol="IPv6", blank=True, null=True)
    ipv4_routeserver = models.BooleanField(verbose_name=_("IPv4 route server client"), default=False)
    ipv6_routeserver = models.BooleanField(verbose_name=_("IPv6 route server client"), default=False)
    ipv4_max_prefix = models.PositiveIntegerField(verbose_name=_("IPv4 max prefixes"), blank=True, null=True)
    ipv6_max_prefix = models.PositiveIntegerField(verbose_name=_("IPv6 max prefixes"), blank=True, null=True)
    as_macro = models.CharField(verbose_name=_("AS macro"), max_length=255, blank=True)
    ipv4_hostname = models.CharField(
        verbose_name=_("IPv4 hostname"), max_length=255, blank=True,
        help_text=_("Reverse DNS name in IXP Manager (superuser key)"),
    )
    ipv6_hostname = models.CharField(
        verbose_name=_("IPv6 hostname"), max_length=255, blank=True,
        help_text=_("Reverse DNS name in IXP Manager (superuser key)"),
    )
    mac_addresses = ArrayField(
        base_field=models.CharField(max_length=17), verbose_name=_("MAC addresses"), default=list, blank=True
    )
    switches = models.ManyToManyField(
        to=Switch, related_name="connections", blank=True, verbose_name=_("switches"),
        help_text=_("Switches with ports of this connection, from the export"),
    )
    port_count = models.PositiveSmallIntegerField(verbose_name=_("ports"), default=0)
    port_speed = models.PositiveBigIntegerField(
        verbose_name=_("port speed (Kbps)"), blank=True, null=True,
        help_text=_("Speed of one port; empty when the ports differ or a speed is unknown"),
    )
    speed = models.PositiveBigIntegerField(
        verbose_name=_("speed (Kbps)"), blank=True, null=True,
        help_text=_("Sum of the port speeds; empty when a speed is unknown"),
    )
    circuit = models.ForeignKey(
        to="circuits.Circuit", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("circuit"),
    )
    ipv4_netbox_address = models.ForeignKey(
        to="ipam.IPAddress", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("IPv4 address object"),
    )
    ipv6_netbox_address = models.ForeignKey(
        to="ipam.IPAddress", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("IPv6 address object"),
    )

    class Meta:
        ordering = ("peering_lan", "member", "key")
        constraints = (
            # one key (the addresses) per member: an address that moves to another member is a new connection
            models.UniqueConstraint(
                fields=("peering_lan", "member", "key"), name="%(app_label)s_%(class)s_unique_member_key"
            ),
        )
        verbose_name = _("member connection")
        verbose_name_plural = _("member connections")

    def __str__(self):
        return f"{self.member} {self.ipv4_address or self.ipv6_address or self.key}"


class SwitchPort(SyncedModel):
    """A port of a switch as IXP Manager lists it (superuser key). member and connection come from IXP Manager;
    interface is set by a user.

    IXP Manager links a port to a customer, not to a connection. The sync sets connection only where that is
    unambiguous: the member has exactly one connection with ports on this switch."""

    switch = models.ForeignKey(to=Switch, on_delete=models.CASCADE, related_name="ports")
    port_id = models.PositiveIntegerField(verbose_name=_("port ID"), help_text=_("Switch port id in IXP Manager"))
    name = models.CharField(verbose_name=_("name"), max_length=255)
    port_type = models.CharField(verbose_name=_("type"), max_length=50, blank=True)
    in_use = models.BooleanField(verbose_name=_("in use"), default=False, help_text=_("A member interface uses the port"))
    customer_name = models.CharField(
        verbose_name=_("customer"), max_length=255, blank=True, help_text=_("Customer using the port, as IXP Manager names it")
    )
    member = models.ForeignKey(
        to=Member, on_delete=models.SET_NULL, related_name="ports", blank=True, null=True, verbose_name=_("member")
    )
    connection = models.ForeignKey(
        to=MemberConnection, on_delete=models.SET_NULL, related_name="switch_ports", blank=True, null=True,
        verbose_name=_("connection"),
    )
    interface = models.ForeignKey(
        to="dcim.Interface", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("interface"),
    )

    class Meta:
        ordering = ("switch", "port_id")
        constraints = (
            models.UniqueConstraint(fields=("switch", "port_id"), name="%(app_label)s_%(class)s_unique_port"),
        )
        verbose_name = _("switch port")
        verbose_name_plural = _("switch ports")

    def __str__(self):
        return self.name or f"{self.switch} #{self.port_id}"


class MemberContact(SyncedModel):
    """A contact from IXP Manager, kept only as far as the plugin setting contacts allows.

    Source export: the role addresses of a member in the IX-F export (peering e-mail, NOC phone and hours; any
    key). Source user: a user account (superuser key, setting all); IXP Manager names one default customer per
    user, which leads to the member once its customer id is known. contact is set by a user."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="contacts")
    source = models.CharField(verbose_name=_("source"), max_length=20, choices=ContactSourceChoices)
    key = models.CharField(
        verbose_name=_("key"), max_length=100, editable=False, help_text=_("Identity within the instance")
    )
    member = models.ForeignKey(
        to=Member, on_delete=models.SET_NULL, related_name="contacts", blank=True, null=True, verbose_name=_("member")
    )
    name = models.CharField(verbose_name=_("name"), max_length=255, blank=True)
    email = models.CharField(verbose_name=_("e-mail"), max_length=254, blank=True)
    phone = models.CharField(verbose_name=_("phone"), max_length=50, blank=True)
    hours = models.CharField(verbose_name=_("hours"), max_length=50, blank=True)
    contact = models.ForeignKey(
        to="tenancy.Contact", on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("contact"),
    )

    class Meta:
        ordering = ("instance", "member", "source", "name")
        constraints = (
            models.UniqueConstraint(fields=("instance", "key"), name="%(app_label)s_%(class)s_unique_key"),
        )
        verbose_name = _("contact")
        verbose_name_plural = _("contacts")

    def __str__(self):
        return self.name or self.email or self.key

    def get_source_color(self):
        return ContactSourceChoices.colors.get(self.source)


class TagMapping(NetBoxModel):
    """Per instance: members with this IXP Manager tag get this NetBox tag (and so do tenants the plugin creates)."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="tag_mappings")
    ixpm_tag = models.CharField(verbose_name=_("IXP Manager tag"), max_length=100)
    tag = models.ForeignKey(to="extras.Tag", on_delete=models.CASCADE, related_name="+", verbose_name=_("NetBox tag"))

    class Meta:
        ordering = ("instance", "ixpm_tag")
        constraints = (
            models.UniqueConstraint(fields=("instance", "ixpm_tag"), name="%(app_label)s_%(class)s_unique_tag"),
        )
        verbose_name = _("tag mapping")
        verbose_name_plural = _("tag mappings")

    def __str__(self):
        return f"{self.ixpm_tag} \u2192 {self.tag}"


class MemberTypeMapping(NetBoxModel):
    """Per instance: tenants the plugin creates for members of this type go into this tenant group."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="member_type_mappings")
    member_type = models.CharField(verbose_name=_("member type"), max_length=50)
    tenant_group = models.ForeignKey(
        to="tenancy.TenantGroup", on_delete=models.CASCADE, related_name="+", verbose_name=_("tenant group")
    )

    class Meta:
        ordering = ("instance", "member_type")
        constraints = (
            models.UniqueConstraint(fields=("instance", "member_type"), name="%(app_label)s_%(class)s_unique_type"),
        )
        verbose_name = _("member type mapping")
        verbose_name_plural = _("member type mappings")

    def __str__(self):
        return f"{self.member_type} \u2192 {self.tenant_group}"


class _TolerantDescriptor(GenericForeignKeyDescriptor):
    """The object of a finding whose model is gone (another plugin uninstalled, its content type still there) is
    None, in lists with prefetching too, instead of an error on every page that shows the finding."""

    def _gone(self, obj):
        ct_id = getattr(obj, self.field.ct_field_attname, None)
        return ct_id is not None and self.field.get_content_type(id=ct_id, using=obj._state.db).model_class() is None

    def get_prefetch_querysets(self, instances, querysets=None):
        return super().get_prefetch_querysets([obj for obj in instances if not self._gone(obj)], querysets)

    def fetch_one(self, instance):
        if self._gone(instance):
            self.field.set_cached_value(instance, None)
        else:
            super().fetch_one(instance)


class _TolerantGenericForeignKey(GenericForeignKey):
    def contribute_to_class(self, cls, name, **kwargs):
        super().contribute_to_class(cls, name, **kwargs)
        setattr(cls, self.attname, _TolerantDescriptor(self))


class DriftFinding(NetBoxModel):
    """A difference between IXP Manager and NetBox, found by the checks after a sync (drift.py).

    One finding per (instance, kind, object) while it is not resolved. A run that no longer sees it resolves it; if it
    comes back later, that is a new finding, so an event rule on "object created" hears about every occurrence. The
    last run that saw it is last_seen (written without a changelog entry)."""

    instance = models.ForeignKey(to=IXPManagerInstance, on_delete=models.CASCADE, related_name="drift_findings")
    kind = models.CharField(verbose_name=_("kind"), max_length=50, choices=DriftKindChoices)
    severity = models.CharField(verbose_name=_("severity"), max_length=20, choices=DriftSeverityChoices)
    status = models.CharField(
        verbose_name=_("status"), max_length=20, choices=DriftStatusChoices, default=DriftStatusChoices.OPEN
    )
    object_type = models.ForeignKey(
        to="contenttypes.ContentType", on_delete=models.CASCADE, related_name="+", verbose_name=_("object type")
    )
    object_id = models.PositiveBigIntegerField(verbose_name=_("object ID"))
    related_object = _TolerantGenericForeignKey(ct_field="object_type", fk_field="object_id")
    object_repr = models.CharField(
        verbose_name=_("object"), max_length=200, help_text=_("The object's name when last seen, kept if it is deleted")
    )
    message = models.CharField(verbose_name=_("message"), max_length=500)
    first_seen = models.DateTimeField(verbose_name=_("first seen"))
    last_seen = models.DateTimeField(verbose_name=_("last seen"))
    resolved_at = models.DateTimeField(verbose_name=_("resolved"), blank=True, null=True)
    acknowledged_by = models.ForeignKey(
        to=settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name="+", blank=True, null=True,
        verbose_name=_("acknowledged by"),
    )
    acknowledged_at = models.DateTimeField(verbose_name=_("acknowledged"), blank=True, null=True)

    class Meta:
        ordering = ("-first_seen", "-pk")
        constraints = (
            models.UniqueConstraint(
                fields=("instance", "kind", "object_type", "object_id"),
                condition=~models.Q(status=DriftStatusChoices.RESOLVED),
                name="%(app_label)s_%(class)s_unique_unresolved",
            ),
        )
        indexes = (models.Index(fields=("object_type", "object_id")),)
        verbose_name = _("drift finding")
        verbose_name_plural = _("drift findings")

    def __str__(self):
        return f"{self.get_kind_display()}: {self.object_repr}"

    def get_severity_color(self):
        return DriftSeverityChoices.colors.get(self.severity)

    def get_status_color(self):
        return DriftStatusChoices.colors.get(self.status)

    def acknowledge(self, user):
        """Open -> acknowledged (changelog entry). Returns False if there was nothing to do."""
        if self.status != DriftStatusChoices.OPEN:
            return False
        self.snapshot()
        self.status, self.acknowledged_by, self.acknowledged_at = DriftStatusChoices.ACKNOWLEDGED, user, timezone.now()
        self.save()
        return True

    def reopen(self):
        """Acknowledged -> open (changelog entry). Returns False if there was nothing to do."""
        if self.status != DriftStatusChoices.ACKNOWLEDGED:
            return False
        self.snapshot()
        self.status, self.acknowledged_by, self.acknowledged_at = DriftStatusChoices.OPEN, None, None
        self.save()
        return True


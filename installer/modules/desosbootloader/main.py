"""Adapt the packaged bootloader job to the DesOS disk page and held device.

The packaged bootloader module declares requiredModules: [partition] although
it only reads global storage (partitions, bootLoader, efiSystemPartition,
firmwareType), which the desosdisk job fills in the same format. With the
DesOS disk page in place of Calamares's partition module, Calamares refuses
to load it ("bootloader@bootloader could not be loaded"). This loads the
packaged main.py under the same bootloader.conf. Only its lookup of the
persistent dpkg update device differs from the stock install job."""
import importlib.util

import libcalamares

UPSTREAM = "/usr/lib/x86_64-linux-gnu/calamares/modules/bootloader/main.py"

_spec = importlib.util.spec_from_file_location("calamares_bootloader", UPSTREAM)
_upstream = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_upstream)


def installed_device_id(device_name, efi):
    """dpkg's future GRUB updates run after the temporary mapping disappears."""
    devices = libcalamares.globalstorage.value("desosGrubDevices") or {}
    return devices.get("esp" if efi else "disk") or None


# get_disk_id is used only by set_grub_debconf_config in Calamares 3.3.14.
# grub-install continues to use the private mapping during this installation.
_upstream.get_disk_id = installed_device_id
pretty_name = _upstream.pretty_name
run = _upstream.run

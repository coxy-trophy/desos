"""Release the private installation disk only after Calamares has unmounted it."""
import sys

import libcalamares

sys.path.insert(0, "/usr/lib/desos/calamares/modules/desosdisk")
import target  # noqa: E402


def pretty_name():
    return "Release the installation disk"


def run():
    storage = libcalamares.globalstorage
    lease = storage.value("desosDiskLease")
    if not lease:
        return ("Missing installation disk", "The installer lost its reference to the selected disk.")
    storage.remove("desosDiskLease")
    try:
        target.release(lease)
    except OSError as error:
        return ("Could not finish writing the installation disk", str(error))
    return None

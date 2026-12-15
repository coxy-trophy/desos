# Vendor repositories

The default image installs Brave from its signed archive and GNOME Text Editor
from Ubuntu. For a private image on a fresh worker, set `DESOS_INCLUDE_VSCODE=1`
when running `image/build-rootfs.sh`. That adds the Microsoft archive and package
and marks the root with `/etc/desos-personal-build`. Never distribute that image.
The public recipe rejects a reused private root. Review other bundled software
separately before distribution.

| Source | Keyring | Key fingerprints |
| --- | --- | --- |
| `brave-browser.sources` | `keyrings/brave-browser-archive-keyring.gpg` | `DBF1 A116 C220 B8C7 164F 9823 0686 B784 2003 8257`, `47D3 2A74 E9A9 E013 A4B4 926C 68D5 13D3 6A73 CD96` (Brave Linux Release) |
| `vscode.sources` | `keyrings/microsoft.gpg` | `BC52 8686 B50D 79E3 39D3 721C EB3E 94AD BE12 29CF` (Microsoft Release signing) |

The keyrings were fetched over HTTPS from
`brave-browser-apt-release.s3.brave.com/brave-browser-archive-keyring.gpg` and
`packages.microsoft.com/keys/microsoft.asc` (de-armoured) on 2026-11-14.
`tests/test_vendor.py` checks the fingerprints, so a changed keyring is a
deliberate, reviewed change.

See the [Microsoft product licence](https://code.visualstudio.com/license).

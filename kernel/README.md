# DesOS preview kernel

This recipe builds official, unmodified Linux **6.18.62** as kernel release
`6.18.62.2-desos`, Debian package version `6.18.62-1desos2`. It never installs a
kernel or changes a bootloader. It builds on DesOS itself, as an ordinary user:
compilation is refused without `--build`, on anything but DesOS (`ID=desos`), and
as root. No other distribution's machine or worker VM is involved.

## Upstream authentication and pin

`source-pin.json` pins the source archive, detached signature, uncompressed tar,
release metadata snapshot and bundled public key by SHA256. The version was a
maintained `longterm` entry (`iseol=false`) in
[official releases.json](https://www.kernel.org/releases.json) on 2026-11-10.
The complete public JSON response is retained in `releases-2026-11-10.json`.

The detached signature is over the **uncompressed tar**, as documented by
[kernel.org signature instructions](https://www.kernel.org/signature.html).
That independently fetched primary documentation lists Greg Kroah-Hartman's
primary fingerprint:

```
647F 2865 4894 E3BD 4571 99BE 38DB BDC8 6092 693E
```

The public `gregkh.asc` key was fetched using the official documented WKD method:

```
gpg --homedir work/kernel/gnupg --batch --auto-key-locate clear,wkd --locate-keys gregkh@kernel.org
gpg --homedir work/kernel/gnupg --armor --export-options export-minimal --export 647F28654894E3BD457199BE38DBBDC86092693E
```

The key fingerprint and signature's `VALIDSIG` primary fingerprint must both
match the pinned fingerprint exactly. A merely successful import, key ID,
`GOODSIG`, or checksum alone is insufficient. Bad, expired or revoked signature
statuses are rejected. GnuPG uses an isolated work keyring with no automatic key
retrieval, and the bundled public key is imported only after its hash and full
primary fingerprint are checked. GnuPG's normal unknown-owner-trust warning is
expected: identity is established by the separately consulted official
fingerprint, without changing personal trust settings. No maintainer secret keys are needed or shipped.

Replaying the recipe uses the frozen metadata snapshot; it does not silently
advance the selected version when upstream releases.json changes. Updates must
explicitly repin and verify the upstream status and maintainer fingerprint.

## Build setup and commands

Build on DesOS with two jobs by default. Allow around 4 GiB of free RAM plus swap
and at least 25 GiB of free disk; the full configuration can need more. The
build tools are ordinary packages; the person installing them runs:

```sh
sudo apt-get install build-essential flex bison libssl-dev libelf-dev libdw-dev kmod bc rsync \
  fakeroot dpkg-dev debhelper dwarves gnupg python3 xz-utils gawk
```

The kernel configuration is DesOS's own: `desos-baseline.config` in this
directory, used unless another baseline is given. It began on 10 Nov 2026 as a
frozen copy of a full generic distribution configuration, which gives broad
hardware coverage. It is now maintained here, and the required fragment in
`kernel_tools.py` is applied over it. Existing authenticated downloads can be
copied into the work directory to avoid downloading them again; `.tar.xz` and
`.tar.sign` keep their exact upstream filenames.

```sh
bash kernel/build.sh --build "$PWD/work/kernel" > work/kernel-build.log 2>&1
```

There is no `localmodconfig` or running-system fallback. The script freezes its
baseline into the work directory, configures with upstream `scripts/config` and
`olddefconfig`, and checks the final effective config.
An existing valid build config is preserved to resume an interrupted build;
use a new work directory after changing the baseline or compiler/config recipe.
The concurrency-only `DESOS_BUILD_JOBS` setting accepts exactly **1, 2, 3 or 4**;
unset defaults to 2 and invalid/empty values fail before work begins. It controls
both outer make and Debian's nested make via `DEB_BUILD_OPTIONS`, and the final
invocation's actual bounded count is written as `build_jobs` in provenance.

```sh
DESOS_BUILD_JOBS=4 bash kernel/build.sh --build "$PWD/work/kernel"
```

To increase concurrency, first gracefully stop the active build and wait until
all old make/compiler processes have exited. Then resume the same work directory
with the unchanged source, baseline, `.config`, toolchain and build identity.
Do not clean the build or run two make trees against one `O=` directory. Kbuild
tracks completed objects/commands and deletes interrupted outputs; changing job
slots alone does not change compiler flags or require a clean rebuild. Record
any earlier concurrency separately in the parent build audit: the final field
records the resumed invocation, not a claim that every object used that count.

Rootless preparatory commands are also available without invoking compilation:

```sh
python3 kernel/kernel_tools.py fetch --work work/kernel
python3 kernel/kernel_tools.py extract --work work/kernel
python3 kernel/kernel_tools.py configure --work work/kernel --baseline kernel/desos-baseline.config
python3 kernel/kernel_tools.py check-config --work work/kernel
python3 -m unittest discover -s tests -p 'test_kernel*.py' -v
```

`extract` authenticates before extraction, then compares all source files to the
signed tar. `verify-tree` repeats that comparison and rejects extra source files.
The kernel source is never patched. All generated build products go to `O=build`.
The recipe uses upstream `bindeb-pkg`, fixed release timestamp/build identity,
`-j${DESOS_BUILD_JOBS:-2}` bounded to four, and `INSTALL_MOD_STRIP=1`. Source, full baseline, final config, toolchain
versions and package hashes make the build inspectable and repeatable. The generated module
signing key also makes independent fresh builds differ byte for byte. Bitwise
identity across different toolchain versions or fresh signing keys is not claimed; provenance captures
the actual build tools. Debian changelog/buildinfo timestamps can also vary.

## Configuration choices and device support

The full DesOS baseline (`desos-baseline.config`) keeps broad device and desktop coverage.
The checked fragment promotes boot essentials, EFI stub/partition support,
ACPI, virtio, storage, USB, FAT/ext4, ISO9660, squashfs xz/zstd, overlay, networking,
namespaces/cgroups and AppArmor/security support. Legacy BIOS boot uses GRUB;
UEFI uses GRUB with the EFI-capable kernel. These config checks do not substitute
for actual BIOS and UEFI boot tests.

Explicit device modules include i915 for Intel HD 620 (`8086:5916`), nouveau for
NVIDIA 940MX (`10de:134d`), iwlwifi/iwlmvm for Intel 3168 (`8086:24fb`), r8169 for
Realtek Ethernet, and HDA Intel/Realtek/HDMI audio. The image must supply matching
firmware packages, especially Intel Wi-Fi firmware. Nouveau is the preview path;
this recipe does not certify proprietary NVIDIA DKMS or all GPU power features.

Debug information/BTF, Rust-in-kernel, WERROR and embedded kernel headers are
disabled to fit the preview build budget. Desktop Rust applications are separate.
The baseline's distribution certificate filenames are removed through `.config` string settings;
there are no source changes. Modules are signed with the ordinary build-generated
`O=build/certs/signing_key.pem` and embedded public certificate. Signature
enforcement is not forced (`MODULE_SIG_FORCE=n`). The generated private key stays
only in the ignored build work directory; every actual `.deb` payload is
checked for private-key filenames and PEM material before provenance is emitted.
Never ship or copy the build work directory. Secure Boot is not certified. Packaging/integration must generate an initramfs
with needed modules and firmware, keep the previous DesOS kernel as the fallback, and test
boot and installation in disposable VMs.

The baseline, which came from a 7.0 generic configuration, has four inherited symbol type warnings when processed
by 6.18: `ANDROID_BINDER_IPC`, `ANDROID_BINDERFS`,
`BOOTPARAM_SOFTLOCKUP_PANIC` and `BOOTPARAM_HUNG_TASK_PANIC`. Upstream
`olddefconfig` normalizes these. Upstream Binder cannot be a module (Ubuntu's
`binder_linux` comes from an Ubuntu source patch), so the fragment builds
`ANDROID_BINDER_IPC` and `ANDROID_BINDERFS` in, from package version
`6.18.62-1desos2`. Android containers such as Waydroid mount binderfs and create
their binder nodes there; there is no `binder_linux` module to load, and Waydroid
falls back to binderfs when its `modprobe` fails. `ANDROID_BINDER_DEVICES` stays
empty, as in the baseline. `1desos1` was built without Binder, so Waydroid
fails on it with "Binder node "binder" for waydroid not found". The final
required-config guard passes.

## Output contract

All deliverable kernel artifacts are in **`WORK/packages/`**:

- `linux-image-6.18.62.2-desos_6.18.62-1desos2_amd64.deb`
- `linux-headers-6.18.62.2-desos_6.18.62-1desos2_amd64.deb`
- Any additional upstream-produced `.deb`, e.g. `linux-libc-dev` (not needed to
  install the boot kernel; do not replace the base libc headers unnecessarily).
- `kernel-provenance.json`, final `config-6.18.62.2-desos`, `baseline.config`,
  `source-pin.json`, signature status/log and `SHA256SUMS`.

The provenance contains public hashes, tool versions, fixed build identity and
upstream fingerprint only. It does not recursively enumerate the work directory or copy
signing material. The image builder should authenticate its local repository
metadata separately and consume the image/headers packages by exact version.
The script does not run `dpkg -i`, initramfs generation or GRUB configuration.

## Kernel release names

The kernel release (`uname -r`) is the upstream version plus the pin's
`localversion`; `python3 kernel/kernel_tools.py release` prints it. The first
DesOS build, `1desos1`, was `6.18.62-desos`. A rebuild of the same upstream
version with a changed configuration gets a new release by raising `.N`:
`1desos2` (Binder) is `6.18.62.2-desos`, the next config-only rebuild would be
`6.18.62.3-desos`. The `.N` form is deliberate:

- A new release name means new package names and new files in `/boot` and
  `/lib/modules`, so the rebuild installs **beside** the previous kernel instead
  of overwriting it, and the previous kernel stays as the fallback.
- It keeps the `-desos` suffix that the boot hooks and tools glob for
  (`vmlinuz-*-desos`).
- `sort -V` puts it above `6.18.62-desos` and below the next upstream release
  (`6.18.64-desos`), so the GRUB hook below selects it. A Ubuntu-style
  `6.18.62-2-desos` would sort *below* `6.18.62-desos` and never become the
  default.

A new upstream version resets the localversion to `-desos`. The build, the
metapackages, the image's evidence file names and the ISO recipe all read the
release from `source-pin.json`.

## Metapackages and kernel upgrades

The packages above are named by version, so apt never replaces one with a
newer one. `image/kernel_metapackage.py` builds `linux-image-desos` and
`linux-headers-desos` (no root, deterministic, a JSON record beside each
`.deb`), versioned like the kernel package and depending on exactly
`linux-image-<release> (= <package_version>)` from `source-pin.json`.
The image installs the kernel through them. After a repin and rebuild, the
new metapackages published in the DesOS origin make `apt upgrade` install the
new kernel beside the old one; the GRUB hook
`/usr/lib/desos/select-upstream-kernel` (kernel `postinst.d`/`postrm.d`) then
saves the newest `-desos` kernel by version order as the default. That
selection is tested against a fixture `/boot` with two and three DesOS
kernels; a real upgrade has not been run.

**What removes old kernels.** The versioned package becomes an automatically
installed dependency that nothing depends on, so it is eligible for removal by
`apt autoremove`. According to apt's documented kernel autoremove rule, apt
protects the running kernel and the two highest-versioned installed
`linux-image-*` packages of any flavour. DesOS installs no Ubuntu kernel
(`system/rootfs/etc/apt/preferences.d/desos-kernel` pins them out of the Ubuntu
archive), so those two should be DesOS kernels; after an upgrade, the previous
DesOS kernel is expected to remain available under Advanced options.

This behavior has not yet been observed on a DesOS system. Verify it after a
real kernel upgrade by checking `apt-mark showauto` and running
`apt autoremove --dry-run`; confirm the previous DesOS image is not proposed
for removal. `apt-config dump` can provide supporting information, but does not
replace that behavioral check. Whether unattended-upgrades removes unused
kernels on DesOS has also not been verified. The 0.1 image installed the
versioned packages by name (manually installed), so on an unmigrated system
they are not removed automatically.

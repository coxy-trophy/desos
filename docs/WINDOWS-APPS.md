# DES Windows: running Windows apps on DesOS

Decided 16 Nov 2026. In scope: **.exe, .msi, and apps installed with PowerShell.**
Out of scope for now: Store, MSIX/AppX, winget, and the background Windows VM.

The aim is for a Windows app to look and behave like a DesOS app. You double-click
`setup.exe`, or paste a PowerShell install line, and the app installs, gets a dock
icon, and opens as an ordinary window. Underneath, a managed Wine runtime does the
work, but Wine itself never shows.

## What this machine already has (checked 16 Nov)

- The kernel builds `ntsync` as a module (`CONFIG_NTSYNC=m`). It is not loaded at
  boot yet, because `/dev/ntsync` is missing.
- The des-comp compositor supports XWayland, so Wine's X11 driver works today.
  Wine's own Wayland driver is a later option.
- The archive's newest Wine is 10.0 (Ubuntu repack), which predates ntsync support.
  We need Wine 11 or newer, packaged into our own signed repo.
- `/dev/kvm` is present, 11 GB of RAM, 4 cores. None of this matters until the VM
  fallback, which is out of scope.

## Parts

1. **Runtime.** A Wine 11+ build with DXVK and VKD3D-Proton, shipped as the
   `desos-windows-runtime` package in the DesOS repo. A modules-load.d entry loads
   `ntsync` at boot, and a udev rule gives the user access to it.
2. **`desos-windows`, the manager.** It runs as the user and keeps one Wine prefix per
   app under `~/.local/share/desos/windows/<app>/`. Each prefix is copied with reflink
   from a prepared template, so creating one is fast. Commands:
   - `install <file.exe|file.msi>`
   - `ps '<powershell line>'`
   - `run <app>`
   - `list`
   - `remove <app>`
   - `repair <app>`, which reinstalls the app's dependencies
3. **Launching on double-click.** A `binfmt_misc` entry for the `MZ` magic, plus MIME
   handlers for .exe, .msi, .bat, .cmd and .ps1. A file that is not installed yet
   goes to `install`. An installed app's exe goes to `run`. A portable exe runs in a
   throwaway prefix, and the user can choose to keep it.
4. **Installing.** Steps, in order:
   1. Create the prefix.
   2. Install the common dependencies: fonts, Visual C++ runtimes, and .NET only
      when the installer needs it.
   3. Run the installer. Progress shows in the status island.
   4. Find the shortcuts it created in the Start Menu and on the Desktop.
   5. Take each shortcut's icon from its exe (icoutils).
   6. Write a DesOS `.desktop` entry that runs `desos-windows run <app>`.

   Wine's own menu builder is turned off, so we avoid its duplicate entries.
5. **PowerShell.** Real PowerShell 7, the Windows build, is preinstalled in the
   template prefix. `ps` runs the pasted line inside a new app prefix, and the same
   steps as in part 4 pick up whatever it installed. This covers `iwr … | iex`
   installers, `Install-Module`, Chocolatey and Scoop, as far as each one works under
   Wine; we have to test this.
6. **Desktop integration.**
   - Windows apps use the DesOS window decorations, the dock, notifications and
     clipboard.
   - Settings gets an "Apps from Windows" page listing them: size, a Remove
     button, a Repair button, and an "Open its C: drive" button.
7. **Compatibility notes.** A small table of known needs per app (extra
   dependencies, Windows version, environment variables) that runs before
   installing. It starts from ProtonDB/WineHQ knowledge and our own tests.

## Taken from the outside proposals (16 Nov)

- **Written in Rust, in the des-ui workspace.** A new `compat/` crate with a
  `des-compat` CLI. The shell talks to it over our usual typed Unix-socket
  protocol, so it can show install progress, list apps and remove them. Windows
  apps use the same app id and lifecycle as Linux apps in the launcher; there is
  no second app system. Add a small user service only if tracking running
  processes needs one.
- **A prefix is not a sandbox.** Run installers and apps under bubblewrap:
  - the app's own prefix is writable;
  - Downloads and anything opened through the portal are readable;
  - the rest of home is hidden by default;
  - network access is on, with an option to turn it off.
- **Pasted PowerShell is shown before it runs.** List what the script will
  download and what it touches, ask for approval, and run it inside the sandbox.
- **Resolve `winget install`, `choco install` and `scoop install` from their
  manifests, without running the tools themselves.** The public winget-pkgs
  manifests give each installer's URL, SHA-256, type (exe/msi/portable) and
  silent switches. Scoop's JSON manifests are mostly portable zips, and
  Chocolatey's nupkg contains a `chocolateyInstall.ps1`. Download the file,
  verify the hash, and install it the same way as part 4. That covers the common
  winget and Chocolatey lines with no Windows parts at all. Entries that are
  MSIX-only stay out of scope.
- **Per-app pins.** Each app records its Wine runner version and Windows version in
  `manifest.json`, so a Wine upgrade can't break an app that works.
- **`des-compat doctor`** checks the runtime: Wine version, `/dev/ntsync`, Vulkan
  for DXVK, XWayland, disk space.
- **Add to the test matrix:** a multi-window app; focus, clipboard, drag and drop;
  fullscreen; display scaling. Test in the QA VM first, not on the daily desktop.
- **MVP acceptance:**
  - double-click → install → it is in the launcher → it runs → uninstall leaves
    nothing behind;
  - no terminal needed;
  - it survives a reboot;
  - one app cannot break another;
  - errors show and can be recovered from;
  - Linux apps are unaffected.

Not taken: 16-bit and XP profiles, MSIX/Store, the Windows VM, and macOS (Darling).
They are out of scope by decision.

## What will not work, and how we say so

Apps that depend on kernel drivers will not work: anti-cheat such as Vanguard and
some kernel-level EAC/BattlEye setups, hardware drivers, and VPN clients that
install drivers. Some DRM will not work either. The manager recognises the common
cases and says "This app needs Windows itself", instead of failing silently.

## Order

1. **Spike.** Install Wine 11 and ntsync by hand. Test a set of apps: Notepad++
   (exe), 7-Zip (msi), VLC, a .NET WinForms app, a Chocolatey install, a PowerShell
   `iwr|iex` installer, and a DX11 game. Record what works.
2. Package the runtime, the ntsync loading and the template prefix.
3. `desos-windows install`/`run`/`remove`, the .desktop and icon steps, and
   launching on double-click.
4. PowerShell (`ps`) and the install progress in the island.
5. The Settings page, the compatibility notes, and the "needs Windows" message.
6. Ship in the ISO, and test in the VM harness.

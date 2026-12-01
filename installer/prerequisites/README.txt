Microsoft runtime prerequisites (auto-downloaded by the build, never committed)
=============================================================================

This folder holds the official Microsoft runtime redistributables that
build-installer.ps1 embeds into the MailDaan setup executable. The files are
downloaded from Microsoft's stable distribution points and verified by their
Authenticode signature (Microsoft Corporation), their file metadata and their
SHA-256 during the build. Microsoft's binaries are embedded verbatim and are
never trimmed, repackaged or otherwise modified.

MailDaan 1.4.4+ runs on the Microsoft Edge WebView2 *Evergreen Runtime* and
does not bundle a private (Fixed Version) copy anymore. The Evergreen Runtime
is preinstalled on Windows 11 and delivered to Windows 10 through Windows
Update, so it is already present on most machines. Setup detects it through
Microsoft's documented registry key ("pv" > 0.0.0.0) and installs it only when
it is genuinely missing.

 - MicrosoftEdgeWebview2Setup.exe  (~2 MB)
     The official Microsoft Edge WebView2 *Evergreen Bootstrapper*. Embedded
     by the STANDARD installer variant. When the runtime is missing, an
     elevated setup runs it with /silent /install; it then downloads and
     installs the matching Evergreen Runtime per-machine from Microsoft.
     Requires an internet connection for that one-time step only. Obtained
     from Microsoft's stable fwlink: https://go.microsoft.com/fwlink/?linkid=2124703

 - MicrosoftEdgeWebView2RuntimeInstallerX64.exe  (~280 MB)
     The official Microsoft Edge WebView2 *Evergreen Standalone Installer
     (x64)*. Embedded by the FULL OFFLINE installer variant. When the runtime
     is missing, an elevated setup runs it with /silent /install for a fully
     offline per-machine install, so the offline variant needs no internet
     connection at any point. Obtained from Microsoft's stable fwlink:
     https://go.microsoft.com/fwlink/?linkid=2124701

 - NDP462-KB3151800-x86-x64-AllOS-ENU.exe  (optional)
     The Microsoft .NET Framework 4.6.2 offline redistributable. Optional
     because every supported Windows 10/11 build already includes .NET
     Framework 4.7.2 or newer as part of the operating system (MailDaan
     requires Windows 10 1809/17763 or later for exactly this reason). If the
     build cannot fetch it, setup still detects .NET Framework 4.6.2+ and
     reports a clear error when it is missing. Drop the official file in this
     folder and it will be embedded and installed automatically when needed.

The Evergreen Runtime is a shared, Microsoft-owned product. MailDaan's
uninstaller deliberately never removes it, exactly as Microsoft's own
applications do.

manifest.json records the SHA-256, size and source URL of each file as it was
verified at build time.

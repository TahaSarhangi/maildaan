; ============================================================================
; MailDaan — Windows x64 installer (Inno Setup), two sharing variants
; ============================================================================
; One Inno Setup script produces both MailDaan installers. They share the
; same application payload, AppId, installation location, version, features
; and user-data protection. The only difference is how the official
; Microsoft Edge WebView2 Evergreen Runtime is secured:
;
;   standard (default, MailDaan-Setup-<version>.exe):
;     the application only. When the Evergreen Runtime is not already
;     installed on the computer, setup installs it from Microsoft with the
;     official WebView2 Runtime Bootstrapper (~2 MB, embedded). That
;     one-time step needs an internet connection; the runtime itself is
;     downloaded from Microsoft's own servers.
;
;   offline (MailDaan-Setup-<version>-offline.exe, published inside
;     MailDaan-Setup-<version>-offline.zip):
;     the application plus the official WebView2 Evergreen Standalone
;     Installer (x64), embedded in the setup executable. It runs only when
;     the runtime is not already present, so installation works with no
;     network connection at all.
;
; In both variants the Evergreen Runtime is a *shared system component*
; owned by Microsoft: setup installs it when missing, services it through
; Windows Update, and the MailDaan uninstaller NEVER removes it (other
; WebView2 applications may depend on it). Nothing else is installed at
; system level.
;
; Once MailDaan is installed, browsing, searching and exporting an existing
; archive needs no network connection at all.
;
; User data (%LOCALAPPDATA%\MailDaan: archives, SQLite databases, .eml
; files, attachments, account settings, application settings) is NEVER
; touched, created, overwritten or deleted by setup or uninstall below.
; ============================================================================

#ifndef MyAppVersion
  #define MyAppVersion "1.5.0"
#endif

#define AppIdGuid "{{F8FF4FD1-7339-4E20-B086-F2E1D3428142}"

#ifndef MailDaanVariant
  #define MailDaanVariant "standard"
#endif

#if (MailDaanVariant != "standard") && (MailDaanVariant != "offline")
  #error MailDaanVariant must be either "standard" or "offline"
#endif

#define WebView2BootstrapperName "MicrosoftEdgeWebview2Setup.exe"
#define WebView2StandaloneName "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
#define DotNetInstallerName "NDP462-KB3151800-x86-x64-AllOS-ENU.exe"

#if MailDaanVariant == "standard"
  #ifexist "prerequisites\" + WebView2BootstrapperName
    #define HasWebView2Bootstrapper
  #else
    #error The official Microsoft Edge WebView2 Evergreen Bootstrapper (MicrosoftEdgeWebview2Setup.exe) is missing from installer\prerequisites. Run build-installer.ps1 to obtain and verify it during the build. The Standard installer cannot repair a missing Evergreen Runtime without it.
  #endif
#else
  #ifexist "prerequisites\" + WebView2StandaloneName
    #define HasWebView2Standalone
  #else
    #error The official Microsoft Edge WebView2 Evergreen Standalone Installer (x64) is missing from installer\prerequisites. Run build-installer.ps1 to obtain and verify it during the build. The Full Offline installer cannot be produced without it.
  #endif
#endif

#ifexist "prerequisites\" + DotNetInstallerName
  #define HasDotNetInstaller
#endif

#ifndef DotNetSha256
  #define DotNetSha256 ""
#endif
#ifndef WebView2BootstrapperSha256
  #define WebView2BootstrapperSha256 ""
#endif
#ifndef WebView2StandaloneSha256
  #define WebView2StandaloneSha256 ""
#endif

[Setup]
AppName=MailDaan
AppVersion={#MyAppVersion}
AppVerName=MailDaan {#MyAppVersion}
AppId={#AppIdGuid}
AppPublisher=Titanium
AppPublisherURL=https://github.com/TahaSarhangi
AppSupportURL=https://github.com/TahaSarhangi/maildaan/issues
AppUpdatesURL=https://github.com/TahaSarhangi/maildaan/releases
AppContact=https://github.com/TahaSarhangi
Appcopyright=© 2026 MailDaan
AppComments=MailDaan - offline email archive and explorer
AppReadmeFile=https://github.com/TahaSarhangi/maildaan#readme
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany=Titanium
VersionInfoDescription=MailDaan {#MyAppVersion} - offline email archive and explorer
VersionInfoProductName=MailDaan
VersionInfoProductTextVersion={#MyAppVersion}
VersionInfoCopyright=© 2026 MailDaan (MIT License)

DefaultDirName={autopf}\MailDaan
DefaultGroupName=MailDaan
DisableProgramGroupPage=yes
AllowNoIcons=yes
UninstallDisplayIcon={app}\MailDaan.exe
UninstallDisplayName=MailDaan

WizardStyle=modern
SetupIconFile=..\assets\maildaan.ico
LicenseFile=..\LICENSE

#if MailDaanVariant == "standard"
  InfoBeforeFile=PREREQUISITES.txt
  OutputBaseFilename=MailDaan-Setup-{#MyAppVersion}
  OutputManifestFile=MailDaan-Setup-{#MyAppVersion}.manifest
#else
  InfoBeforeFile=PREREQUISITES-OFFLINE.txt
  OutputBaseFilename=MailDaan-Setup-{#MyAppVersion}-offline
  OutputManifestFile=MailDaan-Setup-{#MyAppVersion}-offline.manifest
#endif

; ---- Architecture: 64-bit Windows only -------------------------------------
; 'x64os' rejects x86 and ARM64 Windows: MailDaan installs native x64
; binaries (Python, pythonnet, the x64 WebView2Loader) that are not
; verified on any other architecture.
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
; Windows 10 1809 is the oldest build that is both still supported and
; supported by the Microsoft Edge WebView2 Evergreen Runtime; it already
; includes .NET Framework 4.7.2, which satisfies the pythonnet requirement.
MinVersion=10.0.17763

; ---- Privileges ------------------------------------------------------------
; MailDaan installs per-machine into Program Files and, when a runtime
; prerequisite is missing, installs that machine-wide Microsoft component,
; which genuinely requires elevation. One single UAC prompt at the start
; therefore covers everything; prerequisites are never re-elevated.
; Because the Evergreen Runtime is installed per-machine (elevated), it is
; usable by every user account on the computer, including the ordinary
; desktop user that started setup — even when the administrator credentials
; belong to a different account.
PrivilegesRequired=admin
; The only per-user area touched is %LOCALAPPDATA%\MailDaan: its directories
; are pre-created for the installing user (and created on demand by the app
; for any other user). No user data is ever removed by setup or uninstall.
UsedUserAreasWarning=no

; ---- Upgrade housekeeping --------------------------------------------------
; If MailDaan is running during an upgrade, close it (Restart Manager).
CloseApplications=force
CloseApplicationsFilter=MailDaan.exe
RestartApplications=yes

Compression=lzma2/ultra64
SolidCompression=yes
OutputDir=..\dist

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Dirs]
; Create the per-user application directories up front and never remove
; them (or anything inside them) on uninstall: they hold account settings,
; email archives, SQLite databases, attachments and logs.
Name: "{localappdata}\MailDaan"; Flags: uninsneveruninstall
Name: "{localappdata}\MailDaan\accounts"; Flags: uninsneveruninstall
Name: "{localappdata}\MailDaan\logs"; Flags: uninsneveruninstall

[Files]
; ---- The application (PyInstaller one-folder distribution) ----------------
Source: "..\dist\MailDaan\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; ---- Attribution -----------------------------------------------------------
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\third-party-licenses\*"; DestDir: "{app}\third-party-licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
#if MailDaanVariant == "standard"
Source: "PREREQUISITES.txt"; DestDir: "{app}"; Flags: ignoreversion
#else
Source: "PREREQUISITES-OFFLINE.txt"; DestDir: "{app}"; DestName: "PREREQUISITES.txt"; Flags: ignoreversion
#endif
; ---- Embedded Microsoft redistributables (never installed as normal files) --
#ifdef HasWebView2Bootstrapper
Source: "prerequisites\{#WebView2BootstrapperName}"; Flags: dontcopy
#endif
#ifdef HasWebView2Standalone
; nocompression: Microsoft's installer is already squeezed almost as far as
; LZMA2 will take it (measured gain < 1%), while skipping compression saves
; several minutes of build time on this ~280 MB file.
Source: "prerequisites\{#WebView2StandaloneName}"; Flags: dontcopy nocompression
#endif
#ifdef HasDotNetInstaller
Source: "prerequisites\{#DotNetInstallerName}"; Flags: dontcopy
#endif

[InstallDelete]
; On an upgrade, remove the previous PyInstaller internals first so that
; stale native libraries or modules can never be left behind. This only
; ever touches the application folder in Program Files, never user data.
;
; Ordering guarantee: Inno Setup processes [InstallDelete] as the FIRST step
; of installation, while PrepareToInstall below runs even earlier (before
; the in-use check that CloseApplications triggers). A failed prerequisite
; therefore always aborts setup BEFORE this entry runs: the running MailDaan
; is not even closed, no file is deleted, and an existing bundled WebView2
; Fixed Version Runtime (MailDaan 1.4.3 and earlier) is only removed once a
; usable replacement - the system Evergreen Runtime - has been verified.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\MailDaan"; Filename: "{app}\MailDaan.exe"; Comment: "Offline email archive and explorer"
Name: "{group}\Uninstall MailDaan"; Filename: "{uninstallexe}"
Name: "{commondesktop}\MailDaan"; Filename: "{app}\MailDaan.exe"; Tasks: desktopicon; Comment: "Offline email archive and explorer"

[Run]
; Interactive installs keep the normal "Launch MailDaan" check box on the
; final wizard page. The updater's silent hand-off removes that check box
; (the entry runs automatically when skipifsilent is absent) and relaunches
; MailDaan as the ordinary desktop user instead of the elevated installer
; process: runasoriginaluser starts it through the unelevated 'outer' setup
; process that Windows keeps alive when setup was elevated by the shell
; through the standard elevation moniker — which is how the updater starts
; it, never with an explicit 'runas'. The relaunched MailDaan therefore
; runs non-elevated and reads its own user's %LOCALAPPDATA% data. When a
; user starts setup elevated directly (Run as administrator), there is no
; outer process and runasoriginaluser falls back to that same current user,
; never another account's data.
Filename: "{app}\MailDaan.exe"; Description: "{cm:LaunchProgram,MailDaan}"; Flags: postinstall nowait runasoriginaluser

[UninstallDelete]
; Deliberately empty: user data under %LOCALAPPDATA%\MailDaan (email
; archives, SQLite databases, .eml/attachment files, account and
; application settings) must survive uninstallation. Setup only removes
; the files it installed into {app}. The shared Microsoft Edge WebView2
; Evergreen Runtime is installed by Microsoft's own installer (a separate
; product) and is deliberately left in place for other applications.

[Code]
const
  WebView2RuntimeClientKey = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  DotNetInstallerName = '{#DotNetInstallerName}';
  DotNetExpectedSha256 = '{#DotNetSha256}';
  WebView2BootstrapperName = '{#WebView2BootstrapperName}';
  WebView2BootstrapperExpectedSha256 = '{#WebView2BootstrapperSha256}';
  WebView2StandaloneName = '{#WebView2StandaloneName}';
  WebView2StandaloneExpectedSha256 = '{#WebView2StandaloneSha256}';
  #ifdef HasWebView2Bootstrapper
    WebView2BootstrapperBundled = True;
  #else
    WebView2BootstrapperBundled = False;
  #endif
  #ifdef HasWebView2Standalone
    WebView2StandaloneBundled = True;
  #else
    WebView2StandaloneBundled = False;
  #endif
  #ifdef HasDotNetInstaller
    DotNetInstallerBundled = True;
  #else
    DotNetInstallerBundled = False;
  #endif
  #if MailDaanVariant == "standard"
    IsStandardVariant = True;
  #else
    IsStandardVariant = False;
  #endif

var
  RestartNeeded: Boolean;

// ---------------------------------------------------------------------------
// Detection: Microsoft .NET Framework 4.6.2+
// ---------------------------------------------------------------------------
// Required at runtime by the bundled pythonnet (Python for .NET) host that
// pywebview uses on Windows. Every supported Windows 10/11 build ships with
// .NET Framework 4.7.2 or newer as an operating-system component.

function DotNetIsSupported: Boolean;
begin
  Result := IsDotNetInstalled(net462, 0);
end;

// ---------------------------------------------------------------------------
// Detection: Microsoft Edge WebView2 Evergreen Runtime
// ---------------------------------------------------------------------------
// Microsoft's documented method: read the `pv (REG_SZ)` value of the
// EdgeUpdate client key; the runtime is installed when the version is
// greater than 0.0.0.0. The WOW6432Node/HKLM key covers per-machine
// installs (the kind an elevated setup performs, usable by every user
// account on the machine, including the non-elevated user who started
// setup), the native HKLM key is checked as a belt, and the HKCU key
// covers per-user installs.

function WebView2VersionGreaterThanZero(const Version: string): Boolean;
var
  Rest, Part: string;
  P, N: Integer;
begin
  Result := False;
  Rest := Trim(Version);
  while Rest <> '' do
  begin
    P := Pos('.', Rest);
    if P = 0 then
    begin
      Part := Rest;
      Rest := '';
    end
    else
    begin
      Part := Copy(Rest, 1, P - 1);
      Delete(Rest, 1, P);
    end;
    N := StrToIntDef(Part, -1);
    if N < 0 then
      Exit;   // not a numeric version: never claim the runtime is installed
    if N > 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function WebView2RuntimeKeyFound(Root: Integer; const Subkey: string): Boolean;
var
  Version: string;
begin
  Result := False;
  if RegQueryStringValue(Root, Subkey, 'pv', Version) then
    Result := WebView2VersionGreaterThanZero(Version);
end;

function WebView2RuntimeInstalled: Boolean;
begin
  Result := WebView2RuntimeKeyFound(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2RuntimeClientKey) or
            WebView2RuntimeKeyFound(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2RuntimeClientKey) or
            WebView2RuntimeKeyFound(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2RuntimeClientKey);
end;

// ---------------------------------------------------------------------------
// Prerequisite execution helpers
// ---------------------------------------------------------------------------

function PrerequisiteIsIntact(const Path, ExpectedSha256: string): Boolean;
begin
  // The build recorded the official installer's SHA-256 when it embedded it;
  // a mismatch means corruption or tampering and it must never be executed.
  if ExpectedSha256 = '' then
    Result := True
  else
    Result := (UpperCase(GetSHA256OfFile(Path)) = UpperCase(ExpectedSha256));
end;

function RunPrerequisiteInstaller(const Path, Parameters: string;
  out ExitCode: Integer): Boolean;
begin
  ExitCode := -1;
  Result := Exec(Path, Parameters, '', SW_HIDE, ewWaitUntilTerminated, ExitCode);
end;

function InstallerResultMessage(const Name: string; ExitCode: Integer): string;
begin
  Result :=
    'Setup could not install ' + Name + ' (installer exit code ' + IntToStr(ExitCode) + ').' + #13#10#13#10 +
    'MailDaan cannot run without it. Please make sure Windows is up to date ' +
    'and that no other setup is running, then run this setup again.';
end;

function WebView2BootstrapperFailedMessage(ExitCode: Integer): string;
begin
  Result :=
    'MailDaan needs the Microsoft Edge WebView2 Runtime, which is not installed on this computer.' + #13#10#13#10 +
    'Setup tried to install it automatically with the official Microsoft bootstrapper, ' +
    'but that failed (installer exit code ' + IntToStr(ExitCode) + '). This usually means ' +
    'there is no internet connection right now, or that a firewall or proxy blocked the ' +
    'download from Microsoft.' + #13#10#13#10 +
    'Nothing has been changed: no files were installed, MailDaan was not closed, and your ' +
    'existing MailDaan installation (if any) is untouched.' + #13#10#13#10 +
    'Please use the Full Offline Installer instead: download "MailDaan-Setup-{#MyAppVersion}-offline.zip" ' +
    'from https://github.com/TahaSarhangi/maildaan/releases - it contains the complete Microsoft ' +
    'runtime and installs with no internet connection at all.';
end;

function WebView2StandaloneFailedMessage(ExitCode: Integer): string;
begin
  Result :=
    'MailDaan needs the Microsoft Edge WebView2 Runtime, which is not installed on this computer.' + #13#10#13#10 +
    'The embedded official Microsoft Standalone Installer could not install it ' +
    '(installer exit code ' + IntToStr(ExitCode) + ').' + #13#10#13#10 +
    'Nothing has been changed: no files were installed, MailDaan was not closed, and your ' +
    'existing MailDaan installation (if any) is untouched.' + #13#10#13#10 +
    'Make sure no other setup is running and that this copy of the installer is complete, ' +
    'then run this setup again. If the problem persists, install the latest Windows updates ' +
    'first (the Evergreen Runtime is delivered through them), or report the problem in the ' +
    'MailDaan repository.';
end;

// ---------------------------------------------------------------------------
// PrepareToInstall: secure the runtime prerequisites before anything else.
//
// Inno Setup runs this event before the in-use check and before [InstallDelete]
// (the first step of installation), so a failed prerequisite aborts setup with
// the previous installation completely untouched. Microsoft's installers are
// started from the setup's temporary extraction directory; because setup is
// already elevated, they install per-machine, which makes the runtime usable
// by every user account on the computer.
// ---------------------------------------------------------------------------

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExitCode: Integer;
  PrereqPath: string;
  ProgressPage: TOutputProgressWizardPage;
begin
  Result := '';
  RestartNeeded := False;

  ProgressPage := CreateOutputProgressPage('MailDaan', 'Checking runtime prerequisites');
  ProgressPage.SetText('Checking runtime prerequisites...', '');
  ProgressPage.SetProgress(0, 1);
  ProgressPage.Show;
  try
    // ---- Microsoft .NET Framework 4.6.2+ ----------------------------------
    if not DotNetIsSupported then
    begin
      if not DotNetInstallerBundled then
      begin
        Result :=
          'MailDaan requires the Microsoft .NET Framework 4.6.2 runtime, which is ' +
          'not present on this computer.' + #13#10#13#10 +
          'The .NET Framework 4.6.2 or later is included with every supported version ' +
          'of Windows 10 and Windows 11, so this usually means Windows itself needs ' +
          'to be updated.' + #13#10#13#10 +
          'Please run Windows Update, then run this setup again.';
        Exit;
      end;
      ExtractTemporaryFile(DotNetInstallerName);
      PrereqPath := ExpandConstant('{tmp}\') + DotNetInstallerName;
      if not PrerequisiteIsIntact(PrereqPath, DotNetExpectedSha256) then
      begin
        Result := 'The embedded Microsoft .NET Framework installer is corrupted or has been tampered with. Setup cannot continue.';
        Exit;
      end;
      ProgressPage.SetText('Installing the Microsoft .NET Framework runtime...', 'This may take a few minutes');
      ProgressPage.SetProgress(0, 1);
      if (not RunPrerequisiteInstaller(PrereqPath, '/quiet /norestart', ExitCode)) or
         not ((ExitCode = 0) or (ExitCode = 3010)) then
      begin
        Result := InstallerResultMessage('the Microsoft .NET Framework runtime', ExitCode);
        Exit;
      end;
      if ExitCode = 3010 then
        RestartNeeded := True;
      if not DotNetIsSupported then
      begin
        Result := 'The Microsoft .NET Framework runtime was installed but is still not available. Please restart Windows and run this setup again.';
        Exit;
      end;
    end;

    // ---- Microsoft Edge WebView2 Evergreen Runtime ------------------------
    // Runtime already present (Windows 11, most Windows 10 devices, or a
    // previous setup): do nothing and install no runtime at all.
    if not WebView2RuntimeInstalled then
    begin
      if IsStandardVariant then
      begin
        // Embedded official Evergreen Bootstrapper (~2 MB); it downloads the
        // matching runtime from Microsoft and installs it silently.
        ExtractTemporaryFile(WebView2BootstrapperName);
        PrereqPath := ExpandConstant('{tmp}\') + WebView2BootstrapperName;
        if not PrerequisiteIsIntact(PrereqPath, WebView2BootstrapperExpectedSha256) then
        begin
          Result := 'The embedded Microsoft Edge WebView2 bootstrapper is corrupted or has been tampered with. Setup cannot continue.';
          Exit;
        end;
        ProgressPage.SetText('Installing the Microsoft Edge WebView2 Runtime...', 'Downloading from Microsoft (an internet connection is required for this one-time step)');
        ProgressPage.SetProgress(0, 1);
        if (not RunPrerequisiteInstaller(PrereqPath, '/silent /install', ExitCode)) or
           not ((ExitCode = 0) or (ExitCode = 3010)) then
        begin
          Result := WebView2BootstrapperFailedMessage(ExitCode);
          Exit;
        end;
        if ExitCode = 3010 then
          RestartNeeded := True;
      end
      else
      begin
        // Embedded official Evergreen Standalone Installer: fully offline.
        ExtractTemporaryFile(WebView2StandaloneName);
        PrereqPath := ExpandConstant('{tmp}\') + WebView2StandaloneName;
        if not PrerequisiteIsIntact(PrereqPath, WebView2StandaloneExpectedSha256) then
        begin
          Result := 'The embedded Microsoft Edge WebView2 Runtime installer is corrupted or has been tampered with. Setup cannot continue.';
          Exit;
        end;
        ProgressPage.SetText('Installing the Microsoft Edge WebView2 Runtime...', 'This may take a few minutes');
        ProgressPage.SetProgress(0, 1);
        if (not RunPrerequisiteInstaller(PrereqPath, '/silent /install', ExitCode)) or
           not ((ExitCode = 0) or (ExitCode = 3010)) then
        begin
          Result := WebView2StandaloneFailedMessage(ExitCode);
          Exit;
        end;
        if ExitCode = 3010 then
          RestartNeeded := True;
      end;
      if not WebView2RuntimeInstalled then
      begin
        Result := 'The Microsoft Edge WebView2 Runtime was installed but is still not reported as available. Please restart Windows and run this setup again.';
        Exit;
      end;
    end;
  finally
    ProgressPage.Hide;
  end;
end;

function NeedRestart: Boolean;
begin
  // A prerequisite installer asked for a reboot (exit code 3010): prompt the
  // user at the end of a successful installation instead of aborting it.
  Result := RestartNeeded;
end;

function BoolStr(Value: Boolean): string;
begin
  if Value then
    Result := 'yes'
  else
    Result := 'no';
end;

function InitializeSetup: Boolean;
begin
  // Single sanity log line for support purposes; the real prerequisite work
  // happens in PrepareToInstall above.
  Log('MailDaan setup: variant={#MailDaanVariant}, .NET Framework 4.6.2+ present=' + BoolStr(DotNetIsSupported) +
      ', WebView2 Evergreen Runtime present=' + BoolStr(WebView2RuntimeInstalled));
  Result := True;
end;

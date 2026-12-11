#ifndef AppVersion
  #define AppVersion "2.6.0"
#endif
[Setup]
AppId={{B56B815B-297A-4746-8C45-FF20C370B7BB}
AppName=GitHub Commit GUI
AppVersion={#AppVersion}
AppPublisher=GitHub Commit GUI project
DefaultDirName={localappdata}\Programs\GitHub Commit GUI
DefaultGroupName=GitHub Commit GUI
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=GitHubCommitGUI-Windows-x64-Setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\GitHubCommitGUI.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
[Files]
Source: "..\dist\GitHubCommitGUI-Windows-x64.exe"; DestDir: "{app}"; DestName: "GitHubCommitGUI.exe"; Flags: ignoreversion
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
[Icons]
Name: "{autoprograms}\GitHub Commit GUI"; Filename: "{app}\GitHubCommitGUI.exe"
Name: "{autodesktop}\GitHub Commit GUI"; Filename: "{app}\GitHubCommitGUI.exe"; Tasks: desktopicon
[Run]
Filename: "{app}\GitHubCommitGUI.exe"; Description: "Launch GitHub Commit GUI"; Flags: nowait postinstall skipifsilent

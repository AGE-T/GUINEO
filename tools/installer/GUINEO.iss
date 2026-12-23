; GUINEO installer (Inno Setup). Built by tools/installer/build.py, which
; prepares the files and passes Version, Staging, OutDir and Icon.
;
; Per user, no administrator rights: GUINEO writes into its own folder.
; The speech engine and its model (9.3 GB) are downloaded by the first start.

#define NativeModel "models\higgs-audio-v3-native"

[Setup]
AppId={{6E0C3B52-7C0B-4D51-9B0E-6B5F2D0A9E47}
AppName=GUINEO
AppVersion={#Version}
AppVerName=GUINEO {#Version}
AppPublisher=AGE-T
AppPublisherURL=https://github.com/AGE-T/GUINEO
AppUpdatesURL=https://github.com/AGE-T/GUINEO/releases
DefaultDirName={localappdata}\Programs\GUINEO
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile={#Staging}\LICENSE_HIGGS_TTS_3.txt
ExtraDiskSpaceRequired=11000000000
OutputDir={#OutDir}
OutputBaseFilename=GUINEO_{#Version}_Setup
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\GUINEO.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "hu"; MessagesFile: "compiler:Languages\Hungarian.isl"

[CustomMessages]
en.FirstStart=The first start downloads the speech engine and its model (9.3 GB). It can take 10-60 minutes and continues where it stopped if it is interrupted.
hu.FirstStart=Az első indítás letölti a beszédmotort és a modelljét (9,3 GB). Ez 10-60 perc is lehet; ha megszakad, onnan folytatja.
en.NoGpu=No NVIDIA driver was found on this computer.%n%nGUINEO can only generate speech with an NVIDIA graphics card (GTX 16xx, RTX 20xx or newer) and driver 580 or newer.%n%nInstall it anyway?
hu.NoGpu=Ezen a gépen nincs NVIDIA illesztőprogram.%n%nA GUINEO csak NVIDIA kártyával (GTX 16xx, RTX 20xx vagy újabb) és legalább 580-as driverrel tud beszédet készíteni.%n%nTelepítsem így is?
en.DataKept=GUINEO was removed. Your own files (projects, voices, recordings, presets, settings) were kept in this folder:%n%n%1%n%nDelete it if you do not need them.
hu.DataKept=A GUINEO eltávolítva. A saját fájljaid (projektek, hangok, felvételek, presetek, beállítások) megmaradtak ebben a mappában:%n%n%1%n%nHa nem kellenek, törölheted.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; Program folders of an older version; user files are never in these.
Type: filesandordirs; Name: "{app}\engine"; Check: IsOlderGuineo
Type: filesandordirs; Name: "{app}\ui"; Check: IsOlderGuineo
Type: filesandordirs; Name: "{app}\python"; Check: IsOlderGuineo

[Files]
Source: "{#Staging}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\GUINEO"; Filename: "{app}\GUINEO.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\GUINEO"; Filename: "{app}\GUINEO.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\GUINEO.exe"; Description: "{cm:LaunchProgram,GUINEO}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; What the first start and the app made or downloaded. NOT projects, voices,
; outputs, presets and settings.
Type: filesandordirs; Name: "{app}\venv"
Type: filesandordirs; Name: "{app}\native"
Type: filesandordirs; Name: "{app}\{#NativeModel}"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\engine"
Type: filesandordirs; Name: "{app}\ui"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\.cache"
Type: filesandordirs; Name: "{app}\temp"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: filesandordirs; Name: "{app}\tools\__pycache__"
Type: files; Name: "{app}\models\.gitkeep"
Type: files; Name: "{app}\outputs\.gitkeep"
Type: files; Name: "{app}\presets\.gitkeep"
Type: files; Name: "{app}\settings\.gitkeep"
Type: files; Name: "{app}\voices\.gitkeep"
Type: dirifempty; Name: "{app}\models"
Type: dirifempty; Name: "{app}\outputs"
Type: dirifempty; Name: "{app}\presets"
Type: dirifempty; Name: "{app}\projects"
Type: dirifempty; Name: "{app}\settings"
Type: dirifempty; Name: "{app}\voices"
Type: dirifempty; Name: "{app}\tools"
Type: dirifempty; Name: "{app}"

[Code]
function IsOlderGuineo(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\SpeechStudio.py'));
end;

function InitializeSetup(): Boolean;
begin
  Result := FileExists(ExpandConstant('{sysnative}\nvcuda.dll')) or
    (SuppressibleMsgBox(CustomMessage('NoGpu'), mbConfirmation,
                        MB_YESNO, IDYES) = IDYES);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption :=
      WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      CustomMessage('FirstStart');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and
     DirExists(ExpandConstant('{app}')) then
    SuppressibleMsgBox(FmtMessage(CustomMessage('DataKept'),
      [ExpandConstant('{app}')]), mbInformation, MB_OK, IDOK);
end;

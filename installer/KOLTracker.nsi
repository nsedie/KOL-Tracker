Unicode true
RequestExecutionLevel user
!include "MUI2.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\KOLTracker"
!define APP_VERSION "1.1.1"
Name "KOL Tracker"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\KOL Tracker"
BrandingText "KOL Tracker  |  Windows x64"
SetCompressor /SOLID lzma
SetCompressorDictSize 32
SetDatablockOptimize on
ManifestDPIAware true
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "KOL Tracker"
VIAddVersionKey "FileDescription" "KOL Tracker Setup for Windows x64"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "KOL Tracker"
!define MUI_ICON "..\assets\icon.ico"
!define MUI_UNICON "..\assets\icon.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Install KOL Tracker"
!define MUI_WELCOMEPAGE_TEXT "Track brand mentions on Instagram and Facebook and export reports to Excel.$\r$\n$\r$\nSetup installs KOL Tracker for your Windows account. Python is included. Live scans need Google Chrome and a separate login for each selected platform.$\r$\n$\r$\nClose any running copy before updating. Your settings and saved posts are kept separately."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "KOL Tracker is installed"
!define MUI_FINISHPAGE_TEXT "Open KOL Tracker from your desktop or Start menu. Use the Offline shortcut in the Start menu to manage keywords and review saved posts without a session check."
!define MUI_FINISHPAGE_RUN "$INSTDIR\KOL Tracker.exe"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!define MUI_FINISHPAGE_RUN_TEXT "Open KOL Tracker"
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "Close KOL Tracker before continuing. Uninstall removes the app and shortcuts. Your settings, saved posts and browser sessions stay in your Windows profile."
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
    ${IfNot} ${RunningX64}
        MessageBox MB_ICONSTOP "This installer requires 64-bit Windows." /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    SetShellVarContext current
    SetRegView 64
FunctionEnd

Section "KOL Tracker"
    SetOutPath "$INSTDIR"
    SetOverwrite on
    File /r "${PAYLOAD}\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\KOL Tracker"
    CreateShortCut "$SMPROGRAMS\KOL Tracker\KOL Tracker.lnk" "$INSTDIR\KOL Tracker.exe"
    CreateShortCut "$SMPROGRAMS\KOL Tracker\KOL Tracker Offline.lnk" "$INSTDIR\KOL Tracker.exe" "--offline"
    CreateShortCut "$SMPROGRAMS\KOL Tracker\Getting started.lnk" "$INSTDIR\Getting started.txt"
    CreateShortCut "$DESKTOP\KOL Tracker.lnk" "$INSTDIR\KOL Tracker.exe"
    WriteRegStr HKCU "${REGKEY}" "DisplayName" "KOL Tracker"
    WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\KOL Tracker.exe"
    WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${REGKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
    WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
    ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
    WriteRegDWORD HKCU "${REGKEY}" "EstimatedSize" $0
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    SetRegView 64
    Delete "$DESKTOP\KOL Tracker.lnk"
    Delete "$SMPROGRAMS\KOL Tracker\KOL Tracker.lnk"
    Delete "$SMPROGRAMS\KOL Tracker\KOL Tracker Offline.lnk"
    Delete "$SMPROGRAMS\KOL Tracker\Getting started.lnk"
    RMDir "$SMPROGRAMS\KOL Tracker"
    !include "${MANIFEST}"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "${REGKEY}"
SectionEnd

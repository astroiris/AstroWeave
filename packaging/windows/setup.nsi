Unicode true
RequestExecutionLevel user
SetCompressor /SOLID lzma
ManifestSupportedOS all

!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AstroWeave"

Name "AstroWeave ${VERSION}"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\AstroWeave"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "AstroWeave"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "AstroWeave Windows x64 Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "AstroWeave contributors"

!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\AstroWeave.exe"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

!macro require_closed
    System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\AstroWeaveRunning") p .r0'
    ${If} $0 P<> 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_OK|MB_ICONEXCLAMATION "请退出 AstroWeave 桌面和终端，再重新运行安装或卸载。" /SD IDOK
        SetErrorLevel 1
        Quit
    ${EndIf}
!macroend

Function .onInit
    ${IfNot} ${RunningX64}
    ${OrIfNot} ${AtLeastWin10}
        MessageBox MB_OK|MB_ICONSTOP "此安装包需要 Windows 10 或 Windows 11 64 位。" /SD IDOK
        SetErrorLevel 1
        Quit
    ${EndIf}
    SetRegView 64
    SetShellVarContext current
    !insertmacro require_closed
FunctionEnd

Section "AstroWeave"
    !insertmacro require_closed
    SetOutPath "$INSTDIR"
    File /r "${PAYLOAD}\*"
    ; Remove the obsolete distribution metadata from the 0.6.0 installer.
    RMDir /r "$INSTDIR\runtime\Lib\site-packages\astropy_iers_data-0.2026.11.23.0.35.53.dist-info"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\AstroWeave"
    CreateShortcut "$SMPROGRAMS\AstroWeave\AstroWeave.lnk" "$INSTDIR\AstroWeave.exe"
    CreateShortcut "$SMPROGRAMS\AstroWeave\AstroWeave 终端.lnk" "$INSTDIR\astrow.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "AstroWeave"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\AstroWeave.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
    SetRegView 64
    SetShellVarContext current
    !insertmacro require_closed
    Delete "$SMPROGRAMS\AstroWeave\AstroWeave.lnk"
    Delete "$SMPROGRAMS\AstroWeave\AstroWeave 终端.lnk"
    RMDir "$SMPROGRAMS\AstroWeave"
    Delete "$INSTDIR\AstroWeave.exe"
    Delete "$INSTDIR\astrow.exe"
    Delete "$INSTDIR\USB 检查.cmd"
    Delete "$INSTDIR\USB 连接说明.txt"
    Delete "$INSTDIR\docs\观测列表.md"
    Delete "$INSTDIR\docs\观测目标示例.txt"
    Delete "$INSTDIR\docs\大视场星云候选.txt"
    Delete "$INSTDIR\docs\images\自动编排预览.png"
    Delete "$INSTDIR\docs\images\大视场星图.png"
    Delete "$INSTDIR\docs\images\可拍推荐.png"
    Delete "$INSTDIR\docs\images\扩展星表.png"
    RMDir "$INSTDIR\docs\images"
    RMDir "$INSTDIR\docs"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir /r "$INSTDIR\runtime"
    RMDir /r "$INSTDIR\app\astroweave"
    RMDir "$INSTDIR\app"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd

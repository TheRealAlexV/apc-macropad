; APC Macropad NSIS Installer
; Build with: makensis installer.nsi

!define PRODUCT_NAME "APC Macropad"
!define PRODUCT_VERSION "1.0.0"
!define PRODUCT_PUBLISHER "VaninoLLC"
!define PRODUCT_DIR_REGKEY "Software\${PRODUCT_NAME}"
!define PRODUCT_UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${PRODUCT_NAME}"

SetCompressor /SOLID lzma

Name "${PRODUCT_NAME} ${PRODUCT_VERSION}"
OutFile "APC-Macropad-Setup.exe"
InstallDir "$PROGRAMFILES64\APC-Macropad"
RequestExecutionLevel admin

; ── Pages ───────────────────────────────────────────────────────

!include "MUI2.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "assets\icon.ico"
!define MUI_UNICON "assets\icon.ico"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ── Sections ────────────────────────────────────────────────────

Section "Install"
  SetOutPath "$INSTDIR"

  ; Main executable
  File "dist\APC-Macropad.exe"

  ; Default config (will be copied to AppData on first run by the exe)
  File "config.toml"

  ; Create Start Menu entries
  CreateDirectory "$SMPROGRAMS\APC Macropad"
  CreateShortCut "$SMPROGRAMS\APC Macropad\APC Macropad.lnk" "$INSTDIR\APC-Macropad.exe"
  CreateShortCut "$SMPROGRAMS\APC Macropad\APC Macropad Engine.lnk" "$INSTDIR\APC-Macropad.exe" "--start"
  CreateShortCut "$SMPROGRAMS\APC Macropad\MIDI Learn.lnk" "$INSTDIR\APC-Macropad.exe" "--learn"
  CreateShortCut "$SMPROGRAMS\APC Macropad\Uninstall.lnk" "$INSTDIR\uninst.exe"

  ; Optional desktop shortcut for the GUI
  CreateShortCut "$DESKTOP\APC Macropad.lnk" "$INSTDIR\APC-Macropad.exe"

  ; Write uninstaller
  WriteUninstaller "$INSTDIR\uninst.exe"

  ; Registry for Add/Remove Programs
  WriteRegStr HKLM "${PRODUCT_DIR_REGKEY}" "" "$INSTDIR\APC-Macropad.exe"
  WriteRegStr HKLM "${PRODUCT_UNINST_KEY}" "DisplayName" "${PRODUCT_NAME}"
  WriteRegStr HKLM "${PRODUCT_UNINST_KEY}" "UninstallString" "$INSTDIR\uninst.exe"
  WriteRegStr HKLM "${PRODUCT_UNINST_KEY}" "DisplayIcon" "$INSTDIR\APC-Macropad.exe"
  WriteRegStr HKLM "${PRODUCT_UNINST_KEY}" "DisplayVersion" "${PRODUCT_VERSION}"
  WriteRegStr HKLM "${PRODUCT_UNINST_KEY}" "Publisher" "${PRODUCT_PUBLISHER}"
  WriteRegDWORD HKLM "${PRODUCT_UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${PRODUCT_UNINST_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  ; Remove files
  Delete "$INSTDIR\APC-Macropad.exe"
  Delete "$INSTDIR\config.toml"
  Delete "$INSTDIR\uninst.exe"
  RMDir "$INSTDIR"

  ; Remove Start Menu
  Delete "$SMPROGRAMS\APC Macropad\APC Macropad.lnk"
  Delete "$SMPROGRAMS\APC Macropad\APC Macropad Engine.lnk"
  Delete "$SMPROGRAMS\APC Macropad\MIDI Learn.lnk"
  Delete "$SMPROGRAMS\APC Macropad\Uninstall.lnk"
  RMDir "$SMPROGRAMS\APC Macropad"

  ; Remove desktop shortcut
  Delete "$DESKTOP\APC Macropad.lnk"

  ; Remove registry
  DeleteRegKey HKLM "${PRODUCT_UNINST_KEY}"
  DeleteRegKey HKLM "${PRODUCT_DIR_REGKEY}"

  ; Remove user config
  SetShellVarContext current
  Delete "$APPDATA\APC-Macropad\config.toml"
  RMDir "$APPDATA\APC-Macropad"
SectionEnd

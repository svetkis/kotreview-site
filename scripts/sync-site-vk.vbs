' Запуск sync-site-vk.ps1 без окна: WshShell.Run с окном 0.
' Планировщик Windows: wscript.exe //B //Nologo scripts\sync-site-vk.vbs
Option Explicit
Dim sh, scriptDir, ps1
Set sh = CreateObject("WScript.Shell")
scriptDir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
ps1 = scriptDir & "sync-site-vk.ps1"
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & ps1 & """", 0, False

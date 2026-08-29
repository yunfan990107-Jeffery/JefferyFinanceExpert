$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut("$env:USERPROFILE\Desktop\FinanceExpert.lnk")
$Shortcut.TargetPath = "C:\Users\Jeffery\Private\Agent\JefferyFinanceExpert\start.bat"
$Shortcut.IconLocation = "C:\Windows\System32\imageres.dll,109"
$Shortcut.Save()

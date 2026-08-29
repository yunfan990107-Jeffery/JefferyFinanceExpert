Set WshShell = WScript.CreateObject("WScript.Shell")
Set Shortcut = WshShell.CreateShortcut(WshShell.ExpandEnvironmentStrings("%USERPROFILE%") & "\Desktop\FinanceExpert.lnk")
Shortcut.TargetPath = "C:\Users\Jeffery\私人文件\Agent\JefferyFinanceExpert\start.bat"
Shortcut.WorkingDirectory = "C:\Users\Jeffery\私人文件\Agent\JefferyFinanceExpert"
Shortcut.IconLocation = "C:\Windows\System32\imageres.dll,109"
Shortcut.Save()
WScript.Echo "Done"

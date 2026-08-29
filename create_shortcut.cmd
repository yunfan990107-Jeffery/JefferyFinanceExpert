@echo off
set SCRIPT="%TEMP%\mk_shortcut.vbs"
echo Set WshShell = WScript.CreateObject("WScript.Shell") > %SCRIPT%
echo Set Shortcut = WshShell.CreateShortcut("%USERPROFILE%\Desktop\FinanceExpert.lnk") >> %SCRIPT%
echo Shortcut.TargetPath = "%~dp0start.bat" >> %SCRIPT%
echo Shortcut.WorkingDirectory = "%~dp0" >> %SCRIPT%
echo Shortcut.IconLocation = "C:\Windows\System32\imageres.dll,109" >> %SCRIPT%
echo Shortcut.Save >> %SCRIPT%
cscript //nologo %SCRIPT%
del %SCRIPT%
echo Desktop shortcut created: FinanceExpert.lnk
pause

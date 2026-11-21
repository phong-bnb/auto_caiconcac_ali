Set oWS = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
sDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set oLink = oWS.CreateShortcut(oWS.SpecialFolders("Desktop") & "\eBay Phone Automation.lnk")
oLink.TargetPath = sDir & "\run.bat"
oLink.WorkingDirectory = sDir
oLink.Description = "Khoi chay he thong eBay Phone Automation"
oLink.Save
WScript.Echo "Da tao shortcut tren Desktop."

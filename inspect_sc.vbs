Set oWS = CreateObject("WScript.Shell")
sLink = oWS.SpecialFolders("Desktop") & "\eBay Phone Automation.lnk"
Set oL = oWS.CreateShortcut(sLink)
WScript.Echo "Target: " & oL.TargetPath
WScript.Echo "WorkDir: " & oL.WorkingDirectory

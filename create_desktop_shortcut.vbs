Set oWS = CreateObject("WScript.Shell")
sLinkFile = oWS.SpecialFolders("Desktop") & "\eBay Phone Automation.lnk"
Set oLink = oWS.CreateShortcut(sLinkFile)
oLink.TargetPath = "cmd.exe"
oLink.Arguments = "/c ""c:\ebay_phone_automation\run.bat"""
oLink.WorkingDirectory = "c:\ebay_phone_automation"
oLink.Description = "Khoi chay eBay Phone Automation"
oLink.Save

Set oWS = WScript.CreateObject("WScript.Shell")
sLinkFile = oWS.SpecialFolders("Desktop") & "\eBay Phone Automation.lnk"
Set oLink = oWS.CreateShortcut(sLinkFile)
oLink.TargetPath = "c:\ebay_phone_automation\run.bat"
oLink.WorkingDirectory = "c:\ebay_phone_automation"
oLink.Description = "Khoi chay he thong eBay Phone Automation"
oLink.Save

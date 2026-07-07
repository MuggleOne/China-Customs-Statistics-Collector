on clickNamed(targetName)
  tell application "System Events"
    tell process "Microsoft Edge"
      if targetName is "确定" then
        set clickedIt to my clickInsideReverse(front window, targetName)
      else
        set clickedIt to my clickInside(front window, targetName)
      end if
    end tell
  end tell
  if clickedIt is false then error "target not found: " & targetName
end clickNamed

on clickInside(rootElement, targetName)
  tell application "System Events"
    try
      if (name of rootElement as text) is targetName then
        click rootElement
        return true
      end if
    end try
    try
      set childElements to UI elements of rootElement
    on error
      return false
    end try
    repeat with childElement in childElements
      if my clickInside(childElement, targetName) then return true
    end repeat
  end tell
  return false
end clickInside

on clickInsideReverse(rootElement, targetName)
  tell application "System Events"
    try
      if (name of rootElement as text) is targetName then
        click rootElement
        return true
      end if
    end try
    try
      set childElements to UI elements of rootElement
    on error
      return false
    end try
    repeat with childIndex from (count of childElements) to 1 by -1
      set childElement to item childIndex of childElements
      if my clickInsideReverse(childElement, targetName) then return true
    end repeat
  end tell
  return false
end clickInsideReverse

on run argv
  if (count of argv) is 0 then error "missing target name"
  clickNamed(item 1 of argv)
end run

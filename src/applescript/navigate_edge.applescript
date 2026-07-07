on run argv
  if (count of argv) is 0 then error "missing URL"
  set targetURL to item 1 of argv
  tell application "Microsoft Edge"
    activate
    if (count of windows) is 0 then make new window
    set URL of active tab of front window to targetURL
  end tell
end run

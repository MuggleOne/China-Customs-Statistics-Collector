on run
  tell application "Microsoft Edge"
    return execute active tab of front window javascript "document.body ? document.body.innerText : ''"
  end tell
end run

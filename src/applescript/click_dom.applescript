on run argv
  if (count of argv) is 0 then error "missing target name"
  set targetName to item 1 of argv
  set jsCode to "(() => { const wanted = '" & targetName & "'; const items = Array.from(document.querySelectorAll(\"a,button,[role='button'],input[type='button'],input[type='submit']\")); const target = items.find((el) => { const label = (el.innerText || el.value || el.textContent || '').trim(); return label === wanted && el.offsetParent !== null; }); if (!target) return 'NOT_FOUND'; target.click(); return 'CLICKED'; })();"
  tell application "Microsoft Edge"
    set resultText to execute active tab of front window javascript jsCode
  end tell
  return resultText
end run

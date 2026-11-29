echo ===CLEAN-USER-CACHES===
du -sh ~/.cache/filemanager.ubports ~/.cache/openstore.openstore-team 2>/dev/null
rm -rf ~/.cache/filemanager.ubports/* ~/.cache/openstore.openstore-team/* 2>/dev/null
echo cleaned; du -sh ~/.cache 2>/dev/null
echo ===JOURNAL-ERRORS-BOOT===
journalctl -p err -b --no-pager 2>/dev/null | tail -25
echo ===HOME-BIG===
du -sh ~/.[!.]* ~/* 2>/dev/null | sort -rh | head -12

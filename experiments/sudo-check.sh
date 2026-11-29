echo ===WORKER-SUDO===
ssh -p 8022 node@192.168.8.124 'pkg install -y sudo >/dev/null 2>&1; command -v sudo && sudo -n true 2>&1 | head -1; id'
echo ===HEAD-SSH-TO-WORKER===
ssh -p 8022 node@192.168.8.124 'echo ssh-ok'

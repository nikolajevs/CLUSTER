#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot autostart for the cluster head (copy to ~/.termux/boot/)
termux-wake-lock
sshd
sh "$HOME/llm/start-head.sh"

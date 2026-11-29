# One-time: install this PC's SSH key on the Pi (asks for the Pi password once). Safe to delete afterwards.
Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub" | ssh admin@192.168.0.106 "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && echo KEY-OK"

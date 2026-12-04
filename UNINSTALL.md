# Uninstall

Everything is per user except the udev rule.

| Item | Path | Remove with |
|---|---|---|
| udev rule | /etc/udev/rules.d/60-plustek-s410.rules | `sudo rm /etc/udev/rules.d/60-plustek-s410.rules && sudo udevadm control --reload` |
| Launcher entry | ~/.local/share/applications/dev.s410.Scan.desktop | `rm ~/.local/share/applications/dev.s410.Scan.desktop` |
| Commands | ~/.local/bin/s410-scan, ~/.local/bin/s410-scan-gui | `rm ~/.local/bin/s410-scan ~/.local/bin/s410-scan-gui` |
| SANE launcher | ~/.local/bin/s410-sane-run | `rm -f ~/.local/bin/s410-sane-run` |
| SANE backend (and optional extracted runtime) | `${XDG_DATA_HOME:-$HOME/.local/share}/s410` | `rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/s410"` |
| Settings and calibration | ~/.config/s410 | `rm -rf ~/.config/s410` |
| Logs and USB traces | ~/.cache/s410 | `rm -rf ~/.cache/s410` |
| The checkout (app, venv, optional Wine rig) | where you cloned it | `rm -rf <checkout>` |
| Your scans (keep!) | ~/Documents/Scans | — |

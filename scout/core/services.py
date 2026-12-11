"""Service definitions that keep scout running in the background: `scout fetch` on a timer, `scout serve` always."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

SYSTEMD = """\
# Save the three units below as separate files in ~/.config/systemd/user/, then:
#   systemctl --user daemon-reload
#   systemctl --user enable --now scout-fetch.timer scout-web.service
#   loginctl enable-linger $USER          # keep running when you are logged out

# ~/.config/systemd/user/scout-fetch.service
[Unit]
Description=scout: fetch what is due

[Service]
Type=oneshot
WorkingDirectory={home}
ExecStart={scout} fetch

# ~/.config/systemd/user/scout-fetch.timer
[Unit]
Description=scout: fetch every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true

[Install]
WantedBy=timers.target

# ~/.config/systemd/user/scout-web.service
[Unit]
Description=scout: the page and the API

[Service]
WorkingDirectory={home}
ExecStart={scout} serve
Restart=on-failure

[Install]
WantedBy=default.target
"""

LAUNCHD = """\
<!-- Save the two agents below as separate files in ~/Library/LaunchAgents/, then:
       launchctl load ~/Library/LaunchAgents/dev.scout.fetch.plist ~/Library/LaunchAgents/dev.scout.serve.plist -->

<!-- ~/Library/LaunchAgents/dev.scout.fetch.plist -->
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.scout.fetch</string>
  <key>ProgramArguments</key><array><string>{scout}</string><string>fetch</string></array>
  <key>WorkingDirectory</key><string>{home}</string>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><true/>
</dict></plist>

<!-- ~/Library/LaunchAgents/dev.scout.serve.plist -->
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.scout.serve</string>
  <key>ProgramArguments</key><array><string>{scout}</string><string>serve</string></array>
  <key>WorkingDirectory</key><string>{home}</string>
  <key>KeepAlive</key><true/>
</dict></plist>
"""


def render(system: str, home: Path) -> str:
    scout = shutil.which("scout") or f"{sys.executable} -m scout.cli"
    return (SYSTEMD if system == "systemd" else LAUNCHD).format(scout=scout, home=home)

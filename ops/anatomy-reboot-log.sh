#!/bin/bash
# Record a host reboot timestamp. Invoked by anatomy-reboot-log.service.
echo "$(date '+%Y-%m-%d %H:%M:%S') REBOOT" >> /opt/anatomy-app-data/reboot.log

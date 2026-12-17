#!/bin/sh
# Gives ssh the legacy host's password when import-legacy.yml runs rsync (see SSH_ASKPASS in ssh(1)).
printf '%s\n' "$LEGACY_SSH_PASSWORD"

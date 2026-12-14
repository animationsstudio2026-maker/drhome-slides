#!/usr/bin/env bash
# Copy new post files (video + caption .txt) from a Google Drive folder into PostPilot's inbox.
# PostPilot's watch folder then queues them by itself. Run by cron every 5 minutes (see
# deploy/drive-setup.md); safe to run by hand. Read-only on Drive: nothing there is changed or moved.
#
#   deploy/drive-sync.sh            # the rclone remote "gdrive", folder "Videos to Post"
#   DRIVE_FOLDER="My Folder" deploy/drive-sync.sh
#   DRIVE_FOLDER= deploy/drive-sync.sh   # the remote already points at the folder (root_folder_id)
set -euo pipefail
cd "$(dirname "$0")/.."

REMOTE="${DRIVE_REMOTE:-gdrive}"
FOLDER="${DRIVE_FOLDER-Videos to Post}"  # empty is allowed: remote root = the folder
INBOX="${INBOX_DIR:-$PWD/inbox}"
KEEP_DAYS="${KEEP_DAYS:-14}"
mkdir -p "$INBOX"

exec 9>"$INBOX/.sync.lock"
flock -n 9 || exit 0   # a previous run is still going

# Captions first, then videos: a video never shows up without its text.
# Only recent files (the Posted/ subfolder and old files are skipped).
for pattern in "*.txt" "*.mp4" "*.mov"; do
  rclone copy "$REMOTE:$FOLDER" "$INBOX" \
    --filter "- Posted/**" --filter "+ $pattern" --filter "- *" --max-age 3d \
    --drive-scope drive.readonly --no-traverse --transfers 2 --quiet
done

# Free disk space: PostPilot has its own copy once it has imported a file.
find "$INBOX" -maxdepth 1 -type f \( -name '*.mp4' -o -name '*.mov' -o -name '*.txt' \) \
  -mtime +"$KEEP_DAYS" -delete

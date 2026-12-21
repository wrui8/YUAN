#!/bin/sh
set -e

ROOT="${AV_ROOT:-/project}"

# 首次启动（挂载目录为空）自动初始化项目：config.json / voice_profiles.json / tasks.db
if [ ! -f "$ROOT/config.json" ]; then
  echo "[entrypoint] 未发现 $ROOT/config.json，自动初始化项目目录..."
  python -m agent_video.cli init "$ROOT" --name "${PROJECT_NAME:-yuanzuo}"
fi

exec "$@"

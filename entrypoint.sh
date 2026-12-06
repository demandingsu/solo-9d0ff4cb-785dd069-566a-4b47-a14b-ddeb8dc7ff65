#!/bin/sh
set -e

# gunicorn 27 控制套接字需要可写 HOME；容器内统一指向 /tmp
export HOME="${HOME:-/tmp}"

# 建库/升级表结构（幂等），再启动 WSGI
python -c "from app.db import init_db; init_db()"

exec gunicorn --bind 0.0.0.0:8000 \
              --workers "${GUNICORN_WORKERS:-4}" \
              --threads "${GUNICORN_THREADS:-2}" \
              --timeout 60 \
              wsgi:app

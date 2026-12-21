ARG BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
ARG APT_MIRROR=mirrors.aliyun.com

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    AV_ROOT=/project \
    AV_SERVER_HOST=0.0.0.0 \
    AV_SERVER_PORT=8000 \
    AV_SUBTITLE_FONT_FILE=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc

# ffmpeg(含 libass/libx264/libx265) + 中文字体(wqy-zenhei 用于 ASS 字幕烧录) + curl(healthcheck)
RUN if [ -n "${APT_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" \
        /etc/apt/sources.list /etc/apt/sources.list.d/*.sources 2>/dev/null || true; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      fonts-wqy-zenhei \
      curl \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} . \
    && rm -rf /root/.cache/pip

# 前端构建产物（已随仓库提交）+ workflow 模板 + 配置模板 + 入口脚本
COPY web/dist ./web/dist
COPY workflows ./workflows
COPY config.example.json ./
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh && mkdir -p /project

VOLUME ["/project"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "agent_video.cli", "serve", "--root", "/project", "--host", "0.0.0.0", "--port", "8000"]

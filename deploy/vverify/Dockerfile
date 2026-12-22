# 视频 API 验真服务。c2patool 官方只发 x86_64 Linux 版，所以镜像固定 linux/amd64
# （Linux 服务器原生；Mac Docker Desktop 走 Rosetta 仿真，能跑但慢一些）。
FROM --platform=linux/amd64 python:3.12-slim
ARG C2PATOOL_VERSION=0.27.22
# 境内服务器拉不到 deb.debian.org / pypi.org 时传镜像（compose 里由 .env 的 VV_APT_MIRROR / VV_PIP_INDEX 控制），
# 例如腾讯云：VV_APT_MIRROR=mirrors.tencentyun.com  VV_PIP_INDEX=https://mirrors.cloud.tencent.com/pypi/simple
ARG APT_MIRROR=""
ARG PIP_INDEX=""
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s#deb.debian.org#${APT_MIRROR}#g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg openssl ca-certificates curl \
 && curl -fsSL "https://github.com/contentauth/c2pa-rs/releases/download/c2patool-v${C2PATOOL_VERSION}/c2patool-v${C2PATOOL_VERSION}-x86_64-unknown-linux-gnu.tar.gz" -o /tmp/c2p.tgz \
 && mkdir -p /tmp/c2p && tar -xzf /tmp/c2p.tgz -C /tmp/c2p \
 && find /tmp/c2p -type f -name c2patool -exec install -m 0755 {} /usr/local/bin/c2patool \; \
 && rm -rf /tmp/c2p /tmp/c2p.tgz \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir ${PIP_INDEX:+-i "$PIP_INDEX"} numpy==2.1.3 opencv-python-headless==4.10.0.84 \
 && c2patool --version
WORKDIR /app
EXPOSE 8094
CMD ["python", "-u", "/app/app.py"]

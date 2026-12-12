FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends pulseaudio-utils alsa-utils libcap2-bin arp-scan \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# 配布物のパーミッションに依存しないよう、非rootユーザー (appuser) が読める形に正規化する
RUN chmod -R a+rX /app
# cap_add のケイパビリティは root プロセスにしか渡らないため、非rootの appuser で
# 起動する本コンテナでは CAP_NET_RAW が実効にならない。Python バイナリへ
# ファイルケイパビリティを付与し、非rootでも raw ソケットを使えるようにする
# (実効には cap_add 側のバウンディングセットに NET_RAW が必要。同梱 compose で指定済み)
RUN setcap cap_net_raw+ep "$(readlink -f /usr/local/bin/python3)" && setcap cap_net_raw+ep /usr/sbin/arp-scan
RUN useradd -m -u 1000 appuser && mkdir -p /tmp/audio /data && chown -R appuser /tmp/audio /data
USER appuser
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]

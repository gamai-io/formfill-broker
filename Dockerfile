FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      chromium socat ca-certificates fonts-liberation fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir playwright==1.63.0
RUN useradd -m -u 1000 pw
ENV HOME=/home/pw
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh
USER pw
WORKDIR /home/pw
EXPOSE 9222
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

FROM python:3.11-slim

# Install needed tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    nano curl procps passwd && \
    mkdir -p /app /config /scripts /logs

# Copy app source
COPY app/ /app/
COPY requirements.txt /app/requirements.txt
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Install Python dependencies
WORKDIR /app
RUN pip install --no-cache-dir -r requirements.txt

# Set entrypoint with dynamic umask support
ENTRYPOINT ["sh", "-c", "umask ${UMASK:-0002} && exec /entrypoint.sh"]

# Optional: expose Flask port
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=3).close()" || exit 1

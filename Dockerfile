# For hosting Jarvis online (Render, Railway, Fly.io, a home server, ...).
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn
COPY jarvis ./jarvis
ENV JARVIS_DATA_DIR=/data \
    JARVIS_REQUIRE_PASSWORD=1 \
    PORT=8000
VOLUME /data
CMD gunicorn --workers 1 --threads 8 --timeout 300 --bind 0.0.0.0:$PORT jarvis.web:app

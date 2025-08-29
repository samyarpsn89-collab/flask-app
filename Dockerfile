# Lightweight Python base
FROM python:3.11-slim

# System deps for Pillow
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libjpeg62-turbo-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Workdir
WORKDIR /app

# Copy requirements and install
COPY requirements.txt /app/
RUN pip install --no-cache-dir -U pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy app code
COPY uxkxckdco.py /app/app.py
COPY templates /app/templates
COPY gunicorn_conf.py /app/gunicorn_conf.py

# Env
ENV PORT=8000 \
    FLASK_DEBUG=0

# Expose
EXPOSE 8000

# Start with gunicorn
CMD ["gunicorn", "-c", "gunicorn_conf.py", "app:app"]
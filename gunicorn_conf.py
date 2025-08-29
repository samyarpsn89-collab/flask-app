import os

# Bind to the port provided by the hosting platform (defaults to 8000)
bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
workers = 2
threads = 2
worker_class = "gthread"
max_requests = 1000
max_requests_jitter = 100
timeout = 60
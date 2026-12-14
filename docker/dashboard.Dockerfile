# Dashboard: Streamlit only; it reaches the system through the API (DASHBOARD_API_URL).
FROM python:3.11.18-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
WORKDIR /app
RUN pip install --upgrade pip setuptools && pip install "streamlit>=1.50" "httpx>=0.27"
RUN useradd --create-home --uid 10001 app
USER app
COPY --chown=app dashboard dashboard
COPY --chown=app db/seed db/seed
EXPOSE 8501
CMD ["streamlit", "run", "dashboard/app.py", "--server.port", "8501", "--server.address", "0.0.0.0", "--server.headless", "true"]

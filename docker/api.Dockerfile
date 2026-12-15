# API: FastAPI + the agent pipeline + the MiniLM embedder (CPU-only torch keeps the image small).
FROM python:3.11.18-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/data/hf_cache FAISS_INDEX_PATH=/data/faiss/internal.index
WORKDIR /app
RUN pip install --upgrade pip setuptools \
 && pip install torch --index-url https://download.pytorch.org/whl/cpu
# dependencies before source, so a code change does not reinstall them
COPY pyproject.toml .
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
print('\n'.join(p['dependencies'] + p['optional-dependencies']['embeddings']))" > /tmp/req.txt \
 && pip install -r /tmp/req.txt
RUN useradd --create-home --uid 10001 app && mkdir -p /data/faiss /data/hf_cache && chown -R app /data
USER app
RUN python -c "from sentence_transformers import SentenceTransformer as S; S('sentence-transformers/all-MiniLM-L6-v2')"
# the model is baked in above: never contact the Hugging Face Hub at run time
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
# source is owned by root: the app user can read it but never change it
COPY config.py ./
COPY agents agents
COPY api api
COPY config config
COPY db db
COPY graph graph
COPY prompts prompts
COPY schemas schemas
COPY scripts scripts
COPY services services
COPY tools tools
EXPOSE 8000
# one worker: the event bus, rate limiter and run queue live in this process
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

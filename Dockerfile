FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2 MALLOC_MMAP_THRESHOLD_=262144
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY brain brain
COPY server server
COPY web web
# one worker only: tables live in this process's memory
CMD uvicorn server.app:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log

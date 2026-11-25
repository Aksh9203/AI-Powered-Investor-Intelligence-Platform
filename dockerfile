# AWS Lambda worker: docker build --target worker .
# Each function picks its handler by command, e.g. backend.worker.handlers.parse or backend.worker.autostop.handler.
FROM public.ecr.aws/lambda/python:3.12 AS worker
COPY requirements.txt ${LAMBDA_TASK_ROOT}/
# shortcut: installs the app's full requirements (FastAPI, yfinance...) the handlers never import; split a worker list if image size or cold starts matter
RUN pip install --no-cache-dir -r requirements.txt --target "${LAMBDA_TASK_ROOT}"
COPY backend ${LAMBDA_TASK_ROOT}/backend
CMD ["backend.worker.handlers.parse"]

# The app image. It stays the last stage, so a plain `docker build .` builds it.
FROM python:3.12-slim AS app

# Set environment variables for production runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

# Set the working directory inside the container
WORKDIR /app

# Install uv package manager
RUN pip install --no-cache-dir uv

# Copy dependencies first for Docker layer caching
COPY requirements.txt ./

# Install dependencies into system Python
RUN uv pip install --system -r requirements.txt

# Copy application source code
COPY . /app

# Security: Create and switch to unprivileged non-root user (Tier 4)
RUN addgroup --system appgroup && adduser --system --group appuser && \
    chown -R appuser:appgroup /app

USER appuser

# Expose the application port
EXPOSE 8000

# Run uvicorn with multi-worker concurrency for production throughput
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
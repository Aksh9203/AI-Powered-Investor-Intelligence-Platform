# Use a lightweight Python image for the runtime
FROM python:3.12-slim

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
FROM python:3.12-slim

# Prevent interactive prompts and unbuffered logs
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Install system utilities & ffmpeg for audio transcription
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    procps \
    ca-certificates \
    curl \
    git \
    && rm -rf /var/lib/apt/lists/*

# Create application user
RUN useradd -m -s /bin/bash agyuser

WORKDIR /app

# Install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application source code and migrations
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY README.md LICENSE ./

# Ensure uploads directory exists and is writable
RUN mkdir -p /app/uploads && chown -R agyuser:agyuser /app

USER agyuser

# Healthcheck checking bot process vitality
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD pgrep -f "python -m src.bot" > /dev/null || exit 1

CMD ["python", "-m", "src.bot"]

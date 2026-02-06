# ==============================================
# CATTLE VISION GPU WORKER
# Docker image para procesar videos con YOLO
# ==============================================

FROM nvidia/cuda:11.8.0-cudnn8-runtime-ubuntu22.04

# Evitar prompts interactivos
ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Timezone
ENV TZ=UTC

# ============================================
# DEPENDENCIAS DEL SISTEMA
# ============================================
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.10 \
    python3.10-venv \
    python3-pip \
    python3-dev \
    ffmpeg \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender-dev \
    libgomp1 \
    libgl1-mesa-glx \
    wget \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Crear symlink para python
RUN ln -sf /usr/bin/python3.10 /usr/bin/python3 && \
    ln -sf /usr/bin/python3 /usr/bin/python

# Actualizar pip
RUN pip3 install --no-cache-dir --upgrade pip setuptools wheel

# ============================================
# DIRECTORIO DE TRABAJO
# ============================================
WORKDIR /app

# ============================================
# DEPENDENCIAS PYTHON
# ============================================
COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

# ============================================
# MODELO YOLO (pre-incluido en imagen)
# ============================================
# El modelo debe estar en ./models/epoch174.pt al construir
COPY models/epoch174.pt /app/models/epoch174.pt

# Verificar que el modelo existe
RUN test -f /app/models/epoch174.pt && echo "✅ Modelo YOLO incluido" || (echo "❌ Modelo no encontrado" && exit 1)

# ============================================
# CÓDIGO DE LA APLICACIÓN
# ============================================
COPY cow_counter.py .
COPY gpu_worker.py .

# Service account (opcional - puede venir por env var)
COPY firebase-service-account.json .

# ============================================
# PERMISOS
# ============================================
RUN chmod +x /app/gpu_worker.py

# ============================================
# DIRECTORIO TEMPORAL
# ============================================
RUN mkdir -p /tmp/cattle-vision && chmod 777 /tmp/cattle-vision

# ============================================
# HEALTHCHECK
# ============================================
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python3 -c "import torch; print('GPU:', torch.cuda.is_available())" || exit 1

# ============================================
# VARIABLES DE ENTORNO (defaults)
# ============================================
ENV MODEL_PATH=/app/models/epoch174.pt
ENV WORK_DIR=/tmp/cattle-vision
ENV AUTO_SHUTDOWN=true

# ============================================
# ENTRYPOINT
# ============================================
# El worker espera JOB_ID como variable de entorno
CMD ["python3", "/app/gpu_worker.py"]
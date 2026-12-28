FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1

COPY requirements.txt .
RUN pip install -r requirements.txt

# 提前准备本地 tokenizer，用于沿用现有切片策略的 token 计数。
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction; DefaultEmbeddingFunction()(['初始化'])"

# 文档解析依赖单独构建，避免每次业务代码改动重新下载模型。
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.7.1 torchvision==0.22.1
COPY requirements-parsing.txt .
RUN pip install -r requirements-parsing.txt && pip check
ENV HF_HOME=/app/data/model-cache/huggingface DOCLING_ARTIFACTS_PATH=/app/data/model-cache/docling OMP_NUM_THREADS=2

# 分块依赖独立一层，复用已有 Docling、PyTorch 和模型构建缓存。
COPY requirements-chunking.txt .
RUN pip install -r requirements-chunking.txt && pip check

COPY api ./api
COPY knowledge ./knowledge
COPY ingestion ./ingestion
ENV CHROMA_PERSIST_DIRECTORY=/app/data/chroma

EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=5s --start-period=90s --retries=5 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).read()"
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]


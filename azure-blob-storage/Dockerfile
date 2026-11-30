# Azure Blob Storage, an official Sonara module.
#
#   docker build -t sonara-azure-blob-storage azure-blob-storage
#
# The SDK comes from Open-Sonara/Sonara-SDK; pin it with --build-arg SONARA_SDK_REF=<tag or commit>.

FROM python:3.12-slim

ARG SONARA_SDK_REF=main
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AZURE_BLOB_STORAGE_PORT=8080

RUN pip install --no-cache-dir \
    "sonara-sdk @ https://github.com/Open-Sonara/Sonara-SDK/archive/${SONARA_SDK_REF}.zip#subdirectory=python" \
    "httpx>=0.27,<1" \
    "defusedxml>=0.7,<1"

RUN useradd --system --uid 10001 --home-dir /app azure
WORKDIR /app
COPY manifest.json ./manifest.json
COPY module ./module

USER azure
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/manifest.json', timeout=4)"
CMD ["python", "-m", "module.main"]

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL https://github.com/gitleaks/gitleaks/releases/download/v8.21.2/gitleaks_8.21.2_linux_x64.tar.gz | tar -xz -C /usr/local/bin gitleaks
WORKDIR /app
COPY platform/requirements.txt platform-req.txt
COPY test-data-agent/requirements.txt data-req.txt
RUN pip install --no-cache-dir -r platform-req.txt -r data-req.txt semgrep
COPY . .
RUN useradd -m qa && mkdir -p evidence && chown -R qa /app
USER qa
EXPOSE 8080
CMD ["python","-m","uvicorn","app:app","--app-dir","platform","--host","0.0.0.0","--port","8080"]

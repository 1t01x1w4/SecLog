FROM node:24-bookworm-slim AS ui
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm ci --ignore-scripts --no-fund --no-audit
COPY frontend/ ./
COPY examples/vsec-demo.csv examples/approved.csv examples/gateway-audit.csv examples/nginx-demo.jsonl examples/linux-auth.txt examples/windows-security.xml examples/linked-ssh.txt /src/examples/
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SECLOG_DATA=/data SQLITE_TMPDIR=/data
WORKDIR /srv/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 10001:10001 /data
COPY backend/app app/
COPY backend/migrations migrations/
COPY --from=ui /src/frontend/dist /srv/frontend/dist
USER 10001:10001
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--no-proxy-headers","--no-access-log"]

# 多阶段构建前端 SPA 并通过 Nginx 对外提供服务（同时反向代理 /api/ 至 api:8000）
FROM node:22-alpine AS builder

WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
COPY contracts/examples.json /app/contracts/examples.json
# Production image always talks to the real API. Local mock builds use Vite directly.
ENV VITE_USE_MOCK=false
RUN npm run build

FROM nginx:1.27-alpine AS runtime
COPY deploy/nginx/nginx.public.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/web/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=5s --timeout=5s --start-period=10s --retries=6 \
    CMD wget -q -O /dev/null http://127.0.0.1/health || exit 1

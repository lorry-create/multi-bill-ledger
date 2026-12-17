# 多阶段构建前端 SPA 并通过 Nginx 对外提供服务（同时反向代理 /api/ 至 api:8000）
FROM node:22-alpine AS builder

WORKDIR /app
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM nginx:1.27-alpine AS runtime
COPY deploy/nginx/nginx.public.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 80

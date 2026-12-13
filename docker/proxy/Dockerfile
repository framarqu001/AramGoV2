# Built from the repository root (see docker-compose-deploy.yml) so it can compile the React app.

# 1. Build the frontend into static files.
FROM node:26-alpine AS frontend
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# 2. nginx serves those files and forwards the API to Django.
FROM nginx:1.28-alpine

COPY docker/proxy/nginx/* /etc/nginx/
COPY docker/proxy/run.sh /run.sh
COPY --from=frontend /app/dist /vol/frontend

ENV APP_HOST=django
ENV APP_PORT=9000

USER root

RUN apk add --no-cache openssl bash
RUN chmod +x /run.sh

VOLUME /vol/static
VOLUME /vol/www

CMD ["/run.sh"]

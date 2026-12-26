# The console: a static build served by unprivileged nginx (uid 101, port 8080).
# Build from the repository root: docker build -f deploy/docker/console.Dockerfile .
# The build context is limited by console.Dockerfile.dockerignore.
FROM node:22.24.0-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS build
WORKDIR /console
# Dependencies first: this layer is reused until the lock file changes.
COPY console/package.json console/package-lock.json console/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY console/ ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.30.6-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03
USER root
# No stock server and no stock pages: if the templates cannot be written (a read-only
# /etc/nginx/conf.d), nginx has nothing to serve on 8080 and the container fails to start.
RUN rm -f /etc/nginx/conf.d/default.conf && rm -rf /usr/share/nginx/html/*
COPY deploy/docker/console/default.conf.template deploy/docker/console/headers.inc.template /etc/nginx/templates/
COPY deploy/docker/console/05-lotse-connect-src.sh /docker-entrypoint.d/
COPY --from=build /console/dist /usr/share/nginx/html
# Only LOTSE_* variables are filled into the templates; nginx's own $uri stays as it is.
ENV NGINX_ENVSUBST_FILTER="^LOTSE_" LOTSE_CONNECT_SRC=""
USER 101
EXPOSE 8080

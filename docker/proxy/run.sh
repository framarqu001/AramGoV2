#!/bin/bash

set -e

echo "Checking for dhparams.pem"
if [ ! -f "/vol/proxy/ssl-dhparams.pem" ]; then
  echo "dhparams.pem does not exist - creating it"
  openssl dhparam -out /vol/proxy/ssl-dhparams.pem 2048
fi

# Paths Django answers besides /api/: the admin panel lives at ADMIN_URL (see settings.py).
export ADMIN_URL="${ADMIN_URL:-admin/}"
envsubst '${ADMIN_URL} ${APP_HOST} ${APP_PORT}' < /etc/nginx/app.conf.tpl > /etc/nginx/app.conf

echo "Checking for fullchain.pem"
if [ ! -f "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" ]; then
  echo "No SSL cert, enabling HTTP only..."
  envsubst '${DOMAIN} ${APP_HOST} ${APP_PORT}' < /etc/nginx/default.conf.tpl > /etc/nginx/conf.d/default.conf
else
  echo "SSL cert exists, enabling HTTPS..."
  envsubst '${DOMAIN} ${APP_HOST} ${APP_PORT}' < /etc/nginx/default-ssl.conf.tpl > /etc/nginx/conf.d/default.conf
fi

exec nginx -g 'daemon off;'
# The site itself: the React app (static files) plus the Django API. Included by both server templates.

root /vol/frontend;

# Django: the JSON API, the admin panel and the health check.
location ~ ^/(api/|healthz$|${ADMIN_URL}) {
    limit_req            zone=perip burst=40 nodelay;
    limit_conn           connperip 20;
    set $app_upstream    ${APP_HOST}:${APP_PORT};
    uwsgi_pass           $app_upstream;
    include              /etc/nginx/uwsgi_params;
    uwsgi_read_timeout   60s;
    client_max_body_size 1M;
}

# Django's own static files (admin panel CSS/JS).
location /static {
    alias /vol/static;
    expires 7d;
    add_header Cache-Control "public";
    include /etc/nginx/security-headers.conf;
}

# Built app assets have content hashes in their names, so they can be cached forever.
location /assets/ {
    expires 1y;
    add_header Cache-Control "public, immutable";
    include /etc/nginx/security-headers.conf;
    try_files $uri =404;
}

# Never serve dotfiles (.env, .git) even if one ends up in a public folder.
location ~ /\.(?!well-known) {
    deny all;
}

# Everything else is a page of the React app: serve the file if it exists, otherwise index.html
# (the app's router shows the right page, or its own "not found" page). index.html itself is never cached,
# so a deploy reaches every visitor on their next page load.
location / {
    limit_req zone=perip burst=40 nodelay;
    try_files $uri /index.html;
    add_header Cache-Control "no-cache";
    include /etc/nginx/security-headers.conf;
}

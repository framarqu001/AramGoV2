# Shared by every server block below (conf.d files are included inside nginx's http block).
server_tokens off;
# 10 requests/second per client IP, with bursts; protects Django and the Riot API quota.
limit_req_zone $binary_remote_addr zone=perip:10m rate=10r/s;
limit_req_status 429;
limit_conn_zone $binary_remote_addr zone=connperip:10m;
# Re-resolve the app container through Docker's DNS: it gets a new IP whenever it is recreated,
# and a fixed uwsgi_pass would keep sending traffic to the old one (502 until nginx restarts).
resolver 127.0.0.11 valid=10s ipv6=off;

server {
    listen 80;
    server_name ${DOMAIN} www.${DOMAIN};

    location /.well-known/acme-challenge/ {
        root /vol/www/;
    }

    location / {
        return 301 https://$host$request_uri;
    }
}

server {
    listen      443 ssl;
    server_name ${DOMAIN} www.${DOMAIN};

    ssl_certificate     /etc/letsencrypt/live/${DOMAIN}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/${DOMAIN}/privkey.pem;

    include     /etc/nginx/options-ssl-nginx.conf;

    ssl_dhparam /vol/proxy/ssl-dhparams.pem;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "same-origin" always;

    location /static {
        alias /vol/static;
        expires 7d;
        add_header Cache-Control "public";
        # add_header in a location replaces the server-level ones, so repeat them here.
        add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
        add_header X-Content-Type-Options "nosniff" always;
    }

    # Never serve dotfiles (.env, .git) even if one ends up in a static folder.
    location ~ /\.(?!well-known) {
        deny all;
    }


    location = /riot.txt {
        alias /vol/static/static/match_history/texts/riot.txt;
    }


    location / {
        limit_req            zone=perip burst=40 nodelay;
        limit_conn           connperip 20;
        set $app_upstream    ${APP_HOST}:${APP_PORT};
        uwsgi_pass           $app_upstream;
        include              /etc/nginx/uwsgi_params;
        uwsgi_read_timeout   60s;
        client_max_body_size 1M;
    }
}
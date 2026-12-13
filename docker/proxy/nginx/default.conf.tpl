# Shared by every server block below (conf.d files are included inside nginx's http block).
server_tokens off;
# 10 requests/second per client IP, with bursts; protects Django and the Riot API quota.
limit_req_zone $binary_remote_addr zone=perip:10m rate=10r/s;
limit_req_status 429;
limit_conn_zone $binary_remote_addr zone=connperip:10m;

server {
    listen 80;
    server_name ${DOMAIN} www.${DOMAIN};

    location /.well-known/acme-challenge/ {
        root /vol/www/;
    }

    location / {
        limit_req            zone=perip burst=40 nodelay;
        limit_conn           connperip 20;
        uwsgi_pass           ${APP_HOST}:${APP_PORT};
        include              /etc/nginx/uwsgi_params;
        uwsgi_read_timeout   60s;
        client_max_body_size 1M;
    }

    location /static {
        alias /vol/static;
        expires 7d;
        add_header Cache-Control "public";
    }

    # Never serve dotfiles (.env, .git) even if one ends up in a static folder.
    location ~ /\.(?!well-known) {
        deny all;
    }

    location = /riot.txt {
        alias /vol/static/static/match_history/texts/riot.txt;
    }
}

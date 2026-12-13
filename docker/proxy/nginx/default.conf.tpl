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

    include /etc/nginx/app.conf;
}

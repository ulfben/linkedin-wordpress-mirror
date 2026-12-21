#!/usr/bin/env bash
set -euo pipefail

service mariadb start
trap 'service mariadb stop >/dev/null 2>&1 || true' EXIT

for _ in $(seq 1 60); do
    if mariadb-admin ping --silent >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
mariadb-admin ping --silent
mariadb -e 'CREATE DATABASE IF NOT EXISTS wordpress'

wp_path=/tmp/wordpress
rm -rf "$wp_path"
mkdir -p "$wp_path"
wp core download --path="$wp_path"
wp config create --path="$wp_path" --dbname=wordpress --dbuser=root --dbpass= \
    --dbhost=localhost --skip-check
wp core install --path="$wp_path" --url=http://localhost:8080 --title='Importer tests' \
    --admin_user=admin --admin_password=not-a-secret --admin_email=admin@example.org --skip-email
mkdir -p "$wp_path/wp-content/uploads"

export WORDPRESS_TEST_PATH="$wp_path"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest tests.test_wordpress_integration -v

#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
image=linkedin-wordpress-mirror-integration:local

nice -n 10 docker build --tag "$image" --file "$repo_root/tests/wordpress/Dockerfile" "$repo_root/tests/wordpress"
exec nice -n 10 docker run --rm --volume "$repo_root:/work" --workdir /work "$image"

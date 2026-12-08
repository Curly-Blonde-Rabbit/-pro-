#!/bin/sh
set -eu
cd "$(dirname "$0")/opt/dlt-system-console"
cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared wall60_batch.c -o wall60_batch.so
cc -O3 -Wall -Wextra -Werror -fPIC -shared wallpaper_blend.c -o wallpaper_blend.so

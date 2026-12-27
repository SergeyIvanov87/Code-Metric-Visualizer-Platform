#!/bin/sh
set -eu
cd /mnt/file_storage
chmod 0777 .
mkdir -p 1
printf legacy > 1/payload.storage_bin
printf legacy.txt > 1/file_uri
printf 1 > 1/parentId
printf 0 > 1/offset
printf 6 > 1/size

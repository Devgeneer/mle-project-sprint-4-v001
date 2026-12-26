#!/usr/bin/env bash

# Загружает креды S3 из .env файла
# Запускать только так: source ./load_s3_env.sh

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  echo "Запускайте: source ./load_s3_env.sh"
  exit 1
fi
set -a
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/.env"
set +a
export AWS_DEFAULT_REGION="${S3_REGION}"
echo "S3 loaded: bucket=${S3_BUCKET_NAME}"
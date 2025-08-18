#!/usr/bin/env bash
set -euo pipefail
curl -L -o audit_pack.zip http://localhost:8080/admin/export && echo "Wrote audit_pack.zip"

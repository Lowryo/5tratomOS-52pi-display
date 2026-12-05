#!/usr/bin/env bash
# tools/update-checksums.sh - keep the SHA-256 values in install.sh in step with
# oled.py and 5tratum-oled.service.
#
#   tools/update-checksums.sh           rewrite the two SHA256_ lines in install.sh
#   tools/update-checksums.sh --check   exit 1 if they are out of date (changes nothing)
#
# Run it before tagging a release. The tag name must equal RELEASE in install.sh.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

want_py="$(sha256sum oled.py | cut -d' ' -f1)"
want_svc="$(sha256sum 5tratum-oled.service | cut -d' ' -f1)"
have_py="$(sed -n 's/^SHA256_OLED_PY="\([0-9a-f]*\)"$/\1/p' install.sh)"
have_svc="$(sed -n 's/^SHA256_SERVICE="\([0-9a-f]*\)"$/\1/p' install.sh)"

if [[ "${1:-}" == "--check" ]]; then
  if [[ "${want_py}" == "${have_py}" && "${want_svc}" == "${have_svc}" ]]; then
    echo "install.sh checksums are up to date."
    exit 0
  fi
  echo "install.sh checksums are OUT OF DATE; run tools/update-checksums.sh" >&2
  exit 1
fi

sed -i \
  -e "s/^SHA256_OLED_PY=\"[0-9a-f]*\"$/SHA256_OLED_PY=\"${want_py}\"/" \
  -e "s/^SHA256_SERVICE=\"[0-9a-f]*\"$/SHA256_SERVICE=\"${want_svc}\"/" \
  install.sh
echo "install.sh updated:"
grep -E '^(RELEASE|SHA256_)' install.sh

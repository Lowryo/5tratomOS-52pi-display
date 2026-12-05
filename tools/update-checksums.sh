#!/usr/bin/env bash
# tools/update-checksums.sh - keep the SHA-256 values in install.sh in step with
# oled.py and 5tratum-oled.service.
#
#   tools/update-checksums.sh           rewrite the two SHA256_ lines in install.sh
#   tools/update-checksums.sh --check   exit 1 if they are out of date (changes nothing)
#
# Run it when preparing a release (see "Releasing" in the README). With --check
# it also confirms that the files at PINNED_COMMIT are the ones the checksums
# describe, when that commit is available in this clone.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

want_py="$(sha256sum oled.py | cut -d' ' -f1)"
want_svc="$(sha256sum 5tratum-oled.service | cut -d' ' -f1)"
have_py="$(sed -n 's/^SHA256_OLED_PY="\([0-9a-f]*\)"$/\1/p' install.sh)"
have_svc="$(sed -n 's/^SHA256_SERVICE="\([0-9a-f]*\)"$/\1/p' install.sh)"

if [[ "${1:-}" == "--check" ]]; then
  if [[ "${want_py}" != "${have_py}" || "${want_svc}" != "${have_svc}" ]]; then
    echo "install.sh checksums are OUT OF DATE; run tools/update-checksums.sh" >&2
    exit 1
  fi
  echo "install.sh checksums match the local files."
  pinned="$(sed -n 's/^PINNED_COMMIT="\([0-9a-f]*\)"$/\1/p' install.sh)"
  if git cat-file -e "${pinned}^{commit}" 2>/dev/null; then
    pin_py="$(git show "${pinned}:oled.py" | sha256sum | cut -d' ' -f1)"
    pin_svc="$(git show "${pinned}:5tratum-oled.service" | sha256sum | cut -d' ' -f1)"
    if [[ "${pin_py}" != "${have_py}" || "${pin_svc}" != "${have_svc}" ]]; then
      echo "PINNED_COMMIT ${pinned} does NOT contain the files these checksums describe." >&2
      exit 1
    fi
    echo "PINNED_COMMIT ${pinned} contains exactly those files."
  else
    echo "PINNED_COMMIT ${pinned} is not in this clone, so it was not checked."
  fi
  exit 0
fi

sed -i \
  -e "s/^SHA256_OLED_PY=\"[0-9a-f]*\"$/SHA256_OLED_PY=\"${want_py}\"/" \
  -e "s/^SHA256_SERVICE=\"[0-9a-f]*\"$/SHA256_SERVICE=\"${want_svc}\"/" \
  install.sh
echo "install.sh updated:"
grep -E '^(RELEASE|SHA256_)' install.sh

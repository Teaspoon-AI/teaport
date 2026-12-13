#!/usr/bin/env bash
# Prints the cache key of a formal pass (ci.yml's `formal` job): a hash of everything
# brain/formal/check.sh's verdict depends on. The job runs it twice, before the lookup
# and again just before check.sh, and refuses to run when the two differ, so a setting
# added between them (a step-level TLC_* or FORMAL_CHECK_ARGS, a $GITHUB_ENV write)
# cannot be answered by a pass recorded without it. Anything new that a verdict
# depends on goes in here.
set -euo pipefail
: "${JAVA_VERSION:?the version setup-java resolved}" "${TLA_SHA256:?}"
: "${ImageOS:?runner image name (GitHub-hosted runners set it)}" "${ImageVersion:?}"
{
  echo "image $ImageOS $ImageVersion ${RUNNER_ARCH:?}"
  echo "java $JAVA_VERSION"
  echo "jar $TLA_SHA256"
  echo "args ${FORMAL_CHECK_ARGS-}"
  { env | grep '^TLC_' || true; } | sort  # none set today: no match is not an error
  # Path and the content on disk (what TLC reads; a rename changes the key, where
  # hashFiles hashes contents only) of every tracked file under brain/formal but the
  # prose, which TLC never reads. An empty list (run outside the checkout) is an error,
  # not a key: grep -c counts the NUL-separated names, and fails at zero.
  git ls-files -z brain/formal ':(exclude)brain/formal/**.md' | tr '\0' '\n' | grep -c . >/dev/null \
    || { echo "formal-key.sh: no tracked files under brain/formal" >&2; exit 1; }
  git ls-files -z brain/formal ':(exclude)brain/formal/**.md' | xargs -0 sha256sum --
} > "${RUNNER_TEMP:-/tmp}/formal-key-inputs"
head -n 5 "${RUNNER_TEMP:-/tmp}/formal-key-inputs" >&2
sum=$(sha256sum < "${RUNNER_TEMP:-/tmp}/formal-key-inputs")
echo "formal-passed-${sum:0:40}"

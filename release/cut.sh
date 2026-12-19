#!/bin/sh
# A release's cut (src/convergence/cuts.py starts it as a Job in this image, with no
# rights, no key and its three tokens from a Secret it owns): clone the repository and
# the base corpus, sign as the approver's enrolled key through the engine, and run
# `pubrel prepare` on the plan approved. The tokens reach git as a header, never in a
# remote URL. Only a prepare that succeeded reports a pull request to the engine.
set -eu
mkdir -p "$HOME" /work/bin
basic() { printf 'Authorization: Basic %s' "$(printf 'x-access-token:%s' "$1" | base64 -w0)"; }
git -c "http.https://github.com/.extraheader=$(basic "$CORPUS_TOKEN")" clone -q "https://github.com/$CORPUS.git" /work/publet-corpus
git -c "http.https://github.com/.extraheader=$(basic "$GITHUB_TOKEN")" clone -q "https://github.com/$REPOSITORY.git" /work/repo
cd /work/repo
git config http.https://github.com/.extraheader "$(basic "$GITHUB_TOKEN")"
git config user.name "$APPROVED_BY"
git config user.email "$APPROVED_BY@users.noreply.github.com"
# The image's one toolchain is read-only: say so plainly, not as rustup's permission denial.
if [ -f rust-toolchain.toml ]; then
  PINNED=$(sed -n 's/^channel *= *"\(.*\)"/\1/p' rust-toolchain.toml)
  HAVE=$(cd / && rustc --version | cut -d' ' -f2)  # outside the pin, so rustup runs its default
  [ -z "$PINNED" ] || [ "$PINNED" = "$HAVE" ] || {
    echo "this release image has Rust $HAVE; $REPOSITORY pins $PINNED: rebuild the release image" >&2; exit 1; }
fi
# The repository's own pinned pubrules, which its release.json's checks run.
make venv
cat > /work/bin/release-sign <<'SIGN'
#!/bin/sh
# PUB_SIGNER: pub's request and its object on stdin, the signature (hex) on stdout.
# A refusal's reason goes to stderr, which pub shows: curl -f alone would hide it.
answer=$(curl -sS --retry 3 --fail-with-body -H "Authorization: Bearer $RELEASE_TOKEN" -H 'Content-Type: application/json' \
  --data-binary @- "$ENGINE/releases/$RELEASE/sign") || { echo "the engine refused to sign: $answer" >&2; exit 1; }
printf '%s' "$answer" | python3 -c 'import json,sys; print(json.load(sys.stdin)["signature"])'
SIGN
chmod +x /work/bin/release-sign
curl -sS --fail-with-body -H "Authorization: Bearer $RELEASE_TOKEN" "$ENGINE/releases/$RELEASE/key" > /work/key.json \
  || { cat /work/key.json; exit 1; }
# The corpus signs as the one ML-DSA-87 key release.json enrols for the approver: pubrel
# refuses a login with none, or several, and says why.
AUTHOR=$(pubrel signer --package "$PACKAGE" "$APPROVED_BY")
AUTHOR="$AUTHOR" python3 - <<'CONFIG'
import json, os, pathlib
release = json.loads(pathlib.Path("release.json").read_text())
key = json.loads(pathlib.Path("/work/key.json").read_text())
config = pathlib.Path(release.get("corpus", "corpus")) / ".publet" / "config"
config.parent.mkdir(parents=True, exist_ok=True)
lines = [l for l in (config.read_text().splitlines() if config.exists() else [])
         if not l.startswith(("author=", "key-ref="))]
config.write_text("\n".join([*lines, f"author={os.environ['AUTHOR']}", f"key-ref={key['key_ref']}"]) + "\n")
CONFIG
export PUB_SIGNER=/work/bin/release-sign
pubrel prepare --package "$PACKAGE" --approved-by "$APPROVED_BY" --approval "$APPROVAL" \
  --approved-plan "$APPROVED_PLAN" --approved-sha "$APPROVED_SHA" > /work/prepare.out 2>&1 \
  || { cat /work/prepare.out; exit 1; }
cat /work/prepare.out
PR=$(grep -o 'https://github.com/[^ ]*/pull/[0-9]*' /work/prepare.out | tail -1 | sed 's#.*/##')
HEAD=$(gh api "repos/$REPOSITORY/pulls/$PR" --jq .head.sha)
curl -sS --fail-with-body -H "Authorization: Bearer $RELEASE_TOKEN" -H 'Content-Type: application/json' \
  --data "{\"pr\": $PR, \"head_sha\": \"$HEAD\"}" "$ENGINE/releases/$RELEASE/cut"

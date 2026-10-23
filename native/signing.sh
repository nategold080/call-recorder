#!/usr/bin/env bash
# Ensures a local code-signing identity "Call Recorder Local Signing" exists in the login keychain (once per Mac).
# Signing every build with the same certificate keeps the app's designated requirement stable, so macOS keeps the
# Accessibility / Microphone / System Audio grants across rebuilds (ad-hoc signing gives each build a new cdhash).
# The certificate is self-signed and NOT trusted as a root; codesign does not need trust.
# The first codesign may show one keychain dialog asking for your Mac login password: enter it and click "Always Allow" (once). Exit 0 if the identity is usable.
#   native/signing.sh
set -euo pipefail
ID="Call Recorder Local Signing"
KC="$HOME/Library/Keychains/login.keychain-db"
have() { security find-certificate -c "$ID" "$KC" >/dev/null 2>&1; }
have && exit 0
command -v openssl >/dev/null || { echo "openssl missing: cannot create the local signing certificate" >&2; exit 1; }
[ -f "$KC" ] || { echo "login keychain not found" >&2; exit 1; }

TMP=$(mktemp -d)
trap 'rm -f "${TMP:?}/key.pem" "${TMP:?}/cert.pem" "${TMP:?}/cert.p12" "${TMP:?}/openssl.cnf"; rmdir "${TMP:?}" 2>/dev/null || true' EXIT
PASS=$(openssl rand -hex 16)
cat > "$TMP/openssl.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $ID
[ext]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CNF
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$TMP/openssl.cnf" \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" >/dev/null 2>&1
# -legacy keeps the p12 readable by macOS `security` when OpenSSL 3 is in use.
openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$ID" -out "$TMP/cert.p12" -passout "pass:$PASS" -legacy >/dev/null 2>&1 \
  || openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" -name "$ID" -out "$TMP/cert.p12" -passout "pass:$PASS" >/dev/null 2>&1
security import "$TMP/cert.p12" -k "$KC" -T /usr/bin/codesign -P "$PASS" >/dev/null 2>&1 || { echo "could not import the signing certificate" >&2; exit 1; }
# Let codesign use the key without a prompt. This needs the login password, so only try the empty one; if that fails,
# macOS shows one "Always Allow" dialog on the first codesign.
security set-key-partition-list -S apple-tool:,apple: -s -k "" "$KC" >/dev/null 2>&1 || true
have || { echo "signing certificate was not found after import" >&2; exit 1; }
echo "created local code-signing certificate \"$ID\" in the login keychain"

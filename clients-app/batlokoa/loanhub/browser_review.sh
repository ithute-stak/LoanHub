#!/bin/sh
# CI-only Chromium review. A new network namespace is supplied by the workflow.
# No DNS changes, browser sandbox bypass, TLS exceptions or production access.
set -eu
test "${GITHUB_ACTIONS:-}" = true
test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"
test "$(ip -o link show | wc -l)" -eq 1
test "$(id -u)" -ne 0
build=$(realpath "${1:?Compiled review build required}")
chrome=$(realpath "${2:?Installed Chrome required}")
test -d "$build/company"
test -d "$build/borrower"
test -x "$chrome"
test -d "$HOME"
test -z "$(ls -A "$HOME")"
umask 077
# Trust only this disposable root in an isolated browser user's NSS database.
# Keep private keys outside the source, build and package roots.
mkdir -p "$HOME/.pki/nssdb" "$HOME/tls"
cd "$HOME/tls"
openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 1 -keyout ca.key -out ca.pem \
  -subj '/CN=Batlokoa Synthetic Review Root' \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -keyout server.key -out server.csr \
  -subj '/CN=batlokoa.co.ls' >/dev/null 2>&1
cat > server.ext <<'EXT'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EXT
# The optional second logical hostname exists only inside this isolated
# end-to-end OIDC fixture. It uses a disposable certificate, not public DNS.
if test "${4:-}" = --prepare-oidc-only; then
  printf '%s\n' 'subjectAltName=DNS:batlokoa.co.ls,DNS:auth.ithute.co.ls' >> server.ext
else
  printf '%s\n' 'subjectAltName=DNS:batlokoa.co.ls' >> server.ext
fi
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
  -out server.pem -days 1 -sha256 -extfile server.ext >/dev/null 2>&1
openssl verify -CAfile ca.pem -verify_hostname batlokoa.co.ls server.pem
if test "${4:-}" = --prepare-oidc-only; then
  openssl verify -CAfile ca.pem -verify_hostname auth.ithute.co.ls server.pem
fi
certutil -N -d "sql:$HOME/.pki/nssdb" --empty-password
certutil -A -d "sql:$HOME/.pki/nssdb" -n batlokoa-synthetic-review -t 'C,,' -a -i ca.pem
certutil -L -d "sql:$HOME/.pki/nssdb" -n batlokoa-synthetic-review >/dev/null
# CA signing material is not needed by the fixture server or browser.
rm ca.key ca.srl server.csr
cd "$HOME"
script=$(realpath "${3:?Browser review script required}")
# The real ASGI browser review serves HTTPS itself using the same disposable
# CA and server certificate. Preparing these files must not launch a browser.
if test "${4:-}" = --prepare-only || test "${4:-}" = --prepare-oidc-only; then
  test "$#" -eq 4
  exit 0
fi
test "$#" -eq 3
if node -e 'process.exit(typeof WebSocket === "function" ? 0 : 1)'; then
  node "$script" "$build" "$chrome"
else
  node --experimental-websocket "$script" "$build" "$chrome"
fi

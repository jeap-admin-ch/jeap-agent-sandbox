# Combine the image trust roots with the host CA bundle selected for direct endpoints.
if [ -f /run/jeap-host-ca.crt ]; then
    _jeap_ca="$HOME/.cache/jeap-host-ca.pem"
    mkdir -p "$HOME/.cache"
    # Remember the original base, so sourcing this again never merges the result into itself.
    _jeap_base="${JEAP_BASE_CA_FILE:-${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}}"
    [ "$_jeap_base" = "$_jeap_ca" ] && _jeap_base=/etc/ssl/certs/ca-certificates.crt
    export JEAP_BASE_CA_FILE="$_jeap_base"
    cat "$_jeap_base" /run/jeap-host-ca.crt > "$_jeap_ca.tmp" && mv "$_jeap_ca.tmp" "$_jeap_ca"
    export SSL_CERT_FILE="$_jeap_ca"
    export AWS_CA_BUNDLE="$_jeap_ca"
    export CURL_CA_BUNDLE="$_jeap_ca"
    export REQUESTS_CA_BUNDLE="$_jeap_ca"
    export NODE_EXTRA_CA_CERTS="$_jeap_ca"
    # GNU Wget uses its own startup file rather than the CA env variables above.
    _jeap_wgetrc="$HOME/.cache/jeap-wgetrc"
    _jeap_wget_base="${JEAP_BASE_WGETRC:-${WGETRC:-$HOME/.wgetrc}}"
    [ "$_jeap_wget_base" = "$_jeap_wgetrc" ] && _jeap_wget_base="$HOME/.wgetrc"
    export JEAP_BASE_WGETRC="$_jeap_wget_base"
    if [ -r "$_jeap_wget_base" ]; then
        cat "$_jeap_wget_base" > "$_jeap_wgetrc.tmp"
    else
        : > "$_jeap_wgetrc.tmp"
    fi
    printf '\nca_certificate = %s\n' "$_jeap_ca" >> "$_jeap_wgetrc.tmp"
    mv "$_jeap_wgetrc.tmp" "$_jeap_wgetrc"
    export WGETRC="$_jeap_wgetrc"
    unset _jeap_ca _jeap_base _jeap_wgetrc _jeap_wget_base
fi

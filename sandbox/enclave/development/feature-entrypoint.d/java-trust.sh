# Keep the JDK's public roots and add all selected host and gateway CAs in one
# Java process, without modifying the immutable JDK or trusting arbitrary mounts.
if [ -x /opt/jeap-tools/java/bin/java ] && \
   { [ -r /run/jeap-host-ca.crt ] || { [ -n "${ENCLAVE_GATEWAY_CA_CERT_PATH:-}" ] && [ -r "$ENCLAVE_GATEWAY_CA_CERT_PATH" ]; }; }; then
    _jeap_java_store="$HOME/.cache/jeap-java/cacerts"
    mkdir -p "$(dirname "$_jeap_java_store")"
    _jeap_java_base=/opt/jeap-tools/java/lib/security/cacerts
    _jeap_java_source=/opt/jeap-tools/merge-trust.java
    if [ -r /run/jeap-host-ca.crt ] && [ -n "${ENCLAVE_GATEWAY_CA_CERT_PATH:-}" ] && [ -r "$ENCLAVE_GATEWAY_CA_CERT_PATH" ]; then
        JAVA_TOOL_OPTIONS='' /opt/jeap-tools/java/bin/java "$_jeap_java_source" \
            "$_jeap_java_base" /run/jeap-host-ca.crt "$ENCLAVE_GATEWAY_CA_CERT_PATH" "$_jeap_java_store.tmp" >/dev/null 2>&1 && _jeap_java_ok=0 || _jeap_java_ok=1
    elif [ -r /run/jeap-host-ca.crt ]; then
        JAVA_TOOL_OPTIONS='' /opt/jeap-tools/java/bin/java "$_jeap_java_source" \
            "$_jeap_java_base" /run/jeap-host-ca.crt "$_jeap_java_store.tmp" >/dev/null 2>&1 && _jeap_java_ok=0 || _jeap_java_ok=1
    else
        JAVA_TOOL_OPTIONS='' /opt/jeap-tools/java/bin/java "$_jeap_java_source" \
            "$_jeap_java_base" "$ENCLAVE_GATEWAY_CA_CERT_PATH" "$_jeap_java_store.tmp" >/dev/null 2>&1 && _jeap_java_ok=0 || _jeap_java_ok=1
    fi
    if [ "$_jeap_java_ok" -eq 0 ]; then
        mv "$_jeap_java_store.tmp" "$_jeap_java_store"
        export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+$JAVA_TOOL_OPTIONS }-Djavax.net.ssl.trustStore=$_jeap_java_store"
    else
        rm -f "$_jeap_java_store.tmp"
        echo "jeap-agent-sandbox: cannot add session CAs to the Java trust store; Java HTTPS requests may fail." >&2
    fi
    unset _jeap_java_store _jeap_java_base _jeap_java_source _jeap_java_ok
fi

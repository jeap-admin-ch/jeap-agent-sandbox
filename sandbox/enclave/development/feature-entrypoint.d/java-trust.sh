# Sourced after Enclave prepares the session gateway CA. Keep the image's public
# trust roots and add this session's CA without changing the immutable JDK.
# The host CA bundle (/run/jeap-host-ca.crt) is not imported: keytool imports one
# certificate per call, which would noticeably delay every session start. Java
# clients of direct endpoints with private CAs need a project-specific trust store.
if [ -x /opt/jeap-tools/java/bin/keytool ] && [ -n "${ENCLAVE_GATEWAY_CA_CERT_PATH:-}" ] && [ -r "$ENCLAVE_GATEWAY_CA_CERT_PATH" ]; then
    _jeap_java_store="$HOME/.cache/jeap-java/cacerts"
    mkdir -p "$(dirname "$_jeap_java_store")"
    cp /opt/jeap-tools/java/lib/security/cacerts "$_jeap_java_store"
    if JAVA_TOOL_OPTIONS='' /opt/jeap-tools/java/bin/keytool -importcert -noprompt \
        -keystore "$_jeap_java_store" -storepass changeit -alias jeap-session-gateway \
        -file "$ENCLAVE_GATEWAY_CA_CERT_PATH" >/dev/null 2>&1; then
        export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+$JAVA_TOOL_OPTIONS }-Djavax.net.ssl.trustStore=$_jeap_java_store"
    else
        echo "jeap-agent-sandbox: cannot add the gateway CA to the Java trust store; Java HTTPS requests may fail." >&2
    fi
    unset _jeap_java_store
fi

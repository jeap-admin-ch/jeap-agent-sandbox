# Developer npm packages belong to the session user, not the immutable Node tree.
if [ -x /opt/jeap-tools/node/bin/node ]; then
    export npm_config_prefix="${npm_config_prefix:-${NPM_CONFIG_PREFIX:-$HOME/.local}}"
fi

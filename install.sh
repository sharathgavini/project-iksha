#!/bin/sh
# Installs Project Iksha for the current user of a Mac. It needs no administrator rights.
# It only uses one folder, a desktop icon and one line for the command iksha. Running it again updates Iksha.
# For tests: IKSHA_YES=1 answers every question with yes, IKSHA_SOURCE installs another version.
set -eu

fail() {
    echo "$1" >&2
    exit 1
}

main() {
    source=${IKSHA_SOURCE:-https://github.com/sharathgavini/project-iksha/archive/refs/heads/claude/hopeful-ramanujan-e8auqz.zip}
    place=$HOME/.local/share/project-iksha
    [ "$(uname -s)" = Darwin ] || fail "This installation is for a Mac. On Windows, use install.ps1."
    case $(uname -m) in
        arm64) name=uv-aarch64-apple-darwin hash=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
        x86_64) name=uv-x86_64-apple-darwin hash=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
        *) fail "This kind of Mac is not known." ;;
    esac

    cat <<TEXT
This installs Project Iksha for you, without administrator rights.

  Goes to    $place
  Downloads  about 60 MB: Iksha and its own Python. Setup asks separately before it gets more.
  Also       an icon on your desktop, and the command iksha

Your photos and videos are never changed, moved or sent anywhere.
TEXT
    if [ -z "${IKSHA_YES:-}" ]; then
        printf 'Install? Type yes: '
        answer=
        # This script itself may come through standard input, so the answer is read from the terminal.
        read -r answer </dev/tty || true
        case $answer in y | yes | Y | Yes | YES) ;; *) echo "Nothing was installed."; return ;; esac
    fi

    mkdir -p "$place"
    curl -fsSL -o "$place/uv.tar.gz" "https://github.com/astral-sh/uv/releases/download/0.14.0/$name.tar.gz"
    if ! echo "$hash  $place/uv.tar.gz" | shasum -a 256 -c - >/dev/null; then
        rm "$place/uv.tar.gz"
        fail "A download was not the expected file, so it was deleted. Try again later."
    fi
    tar -xzf "$place/uv.tar.gz" -C "$place" --strip-components 1
    rm "$place/uv.tar.gz"

    # Everything stays in this one folder, also the Python.
    (
        export UV_TOOL_DIR="$place/tools" UV_TOOL_BIN_DIR="$place/bin" UV_PYTHON_INSTALL_DIR="$place/python"
        export UV_CACHE_DIR="$place/cache" UV_NO_CONFIG=1 UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_INSTALL_BIN=0
        "$place/uv" tool install --quiet --force --reinstall --python 3.12.16 "project-iksha @ $source"
        "$place/uv" tool update-shell --quiet || echo "The command iksha is only at $place/bin/iksha"
        "$place/uv" cache clean --quiet
    ) || fail "Iksha could not be installed. If it is open, close it and try again."

    iksha=$place/bin/iksha
    "$iksha" shortcut --new || echo "The icon was not made. You can start Iksha with: iksha start"
    echo
    if [ -n "${IKSHA_YES:-}" ]; then
        "$iksha" setup --yes
    else
        "$iksha" setup </dev/tty
    fi || echo "Setup did not finish. Iksha works without it. To try again, run: iksha setup"
    echo
    echo 'Project Iksha is installed. Double-click "Project Iksha" on your desktop,'
    echo 'or open a new window and run: iksha start'
    echo
    echo 'To update: close Iksha and run this installation again. To remove Iksha, which keeps your catalogue:'
    echo 'curl -fsSL https://raw.githubusercontent.com/sharathgavini/project-iksha/claude/hopeful-ramanujan-e8auqz/uninstall.sh | sh'
}

# The last line, so that nothing runs if the download of this file was cut off.
main

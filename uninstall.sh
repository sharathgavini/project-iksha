#!/bin/sh
# Removes Project Iksha from a Mac: its folder, the desktop icon and the lines for the command iksha.
# The catalogue stays, with all clips and decisions. Photos and videos are not touched.
# For tests: IKSHA_YES=1 answers the question with yes.
set -eu

fail() {
    echo "$1" >&2
    exit 1
}

main() {
    place=$HOME/.local/share/project-iksha
    icon="$HOME/Desktop/Project Iksha.command"
    state=${IKSHA_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/iksha}
    [ -d "$place" ] || fail "Project Iksha is not installed here: $place"
    inside=$(find "$place" -name catalogue.iksha.db)
    [ -z "$inside" ] || fail "Nothing was removed, because a catalogue is inside the program folder. Move it first: $inside"
    # An icon that opens another Iksha stays. The own one also knows where its catalogue is.
    if [ -f "$icon" ] && grep -qF "Made by: iksha shortcut" "$icon" && grep -qF "$place/" "$icon"; then
        own=yes
        state=$(sed -n 's/.* --state \(.*\) start$/\1/p' "$icon")
    else
        own=
    fi

    cat <<TEXT
This removes Project Iksha.

  Removed  $place
           ${own:+the icon on your desktop, and }the command iksha
  Stays    $state
           Your catalogue with all clips and decisions. The picture model and FFmpeg are there too.

Your photos and videos are not touched.
TEXT
    if [ -z "${IKSHA_YES:-}" ]; then
        printf 'Remove? Type yes: '
        answer=
        # This script itself may come through standard input, so the answer is read from the terminal.
        { read -r answer </dev/tty; } 2>/dev/null || true
        case $answer in y | yes | Y | Yes | YES) ;; *) echo "Nothing was removed."; return ;; esac
    fi
    ! pgrep -f "$place/" >/dev/null || fail "Nothing was removed, because Iksha is open. Close its window and try again."

    [ -z "$own" ] || rm "$icon"
    line="export PATH=\"$place/bin:\$PATH\""
    for file in "${ZDOTDIR:-$HOME}/.zshenv" "${ZDOTDIR:-$HOME}/.zshrc" "$HOME/.bash_profile" "$HOME/.bashrc" "$HOME/.profile"; do
        if [ -f "$file" ] && grep -qxF "$line" "$file"; then
            # Only this line, and the comment "# uv" directly before it. Writing into the file keeps links and rights.
            kept=$(LINE=$line awk '
                $0 == ENVIRON["LINE"] { held = 0; next }
                held { print "# uv"; held = 0 }
                $0 == "# uv" { held = 1; next }
                { print }
                END { if (held) print "# uv" }' "$file"; echo x)
            printf '%s' "${kept%x}" >"$file"
        fi
    done
    rm -rf "$place"  # Last, so that an interrupted removal can be repeated.
    echo
    echo "Project Iksha is removed. If you do not need your catalogue any more, delete this folder yourself: $state"
}

# The last line, so that nothing runs if the download of this file was cut off.
main

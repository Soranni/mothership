#!/bin/sh
# Mothership's installer:  curl -fsSL <raw address>/install.sh | sh
#
# Clones Mothership into ${XDG_DATA_HOME:-~/.local/share}/mothership (or updates it there) and links
# ~/.local/bin/mothership to it. Runs as you, never as root; installs no system packages, asks for
# no sudo, sends nothing anywhere. `sh install.sh --uninstall` takes it away again (--yes: without asking).
#
# MOTHERSHIP_REPO and MOTHERSHIP_REF choose another clone address or branch/tag.
set -eu

DEFAULT_REPO="https://github.com/Soranni/mothership"

say() { printf '%s\n' "$*"; }
fail() { printf 'mothership install: %s\n' "$*" >&2; exit 1; }

# A yes/no from the person at the terminal, even under `curl | sh` (stdin is the script then).
# No terminal at all: no.
ask_yes() {
    (: </dev/tty) 2>/dev/null || return 1
    printf '%s [y/N] ' "$1" >/dev/tty
    read -r answer </dev/tty || return 1
    case "$answer" in y|Y|yes|Yes|YES|j|J|ja) return 0 ;; *) return 1 ;; esac
}

check_tools() {
    command -v git >/dev/null 2>&1 || fail "git is needed. Debian/Ubuntu: sudo apt install git; Fedora: sudo dnf install git; macOS: xcode-select --install"
    command -v python3 >/dev/null 2>&1 || fail "Python 3.11 or newer is needed (python3). Debian/Ubuntu: sudo apt install python3; macOS: brew install python"
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null \
        || fail "Python 3.11 or newer is needed; python3 here is $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo unknown). Install a newer one from your system's packages or python.org, and make it the python3 on your PATH."
}

fetch() {
    repo="$1" ref="$2" dir="$3"
    if [ -e "$dir" ] && [ ! -d "$dir/.git" ]; then
        fail "$dir is there but is not a git clone; move it away and run this again"
    fi
    if [ -d "$dir/.git" ]; then
        if [ -n "$(git -C "$dir" status --porcelain --untracked-files=no)" ]; then
            fail "$dir has local changes; nothing was touched. Commit or stash them (git -C \"$dir\" stash), then run this again"
        fi
        say "Updating $dir"
        if [ -n "$ref" ]; then
            git -C "$dir" pull --ff-only --quiet "$repo" "$ref" \
                || fail "$dir could not be brought up to date without merging; see git -C \"$dir\" status"
        else
            git -C "$dir" pull --ff-only --quiet \
                || fail "$dir could not be brought up to date without merging; see git -C \"$dir\" status"
        fi
    else
        say "Cloning $repo into $dir"
        mkdir -p "$(dirname "$dir")"
        if [ -n "$ref" ]; then
            git clone --quiet --branch "$ref" -- "$repo" "$dir" || fail "git clone of $repo failed"
        else
            git clone --quiet -- "$repo" "$dir" || fail "git clone of $repo failed"
        fi
    fi
    [ -f "$dir/mothership" ] || fail "$dir holds no mothership script; is $repo the right address?"
}

# The file the user's own shell reads at start: zsh (a Mac's default) ~/.zshrc, bash ~/.bashrc,
# anything else ~/.profile, written out in full. $SHELL is the login shell, not this `sh`.
rc_file() {
    case "${SHELL##*/}" in
        zsh) echo "$HOME/.zshrc" ;;
        bash) echo "$HOME/.bashrc" ;;
        *) echo "$HOME/.profile" ;;
    esac
}

link() {
    dir="$1" bin="$2"
    mkdir -p "$bin"
    if [ -e "$bin/mothership" ] && [ ! -L "$bin/mothership" ]; then
        fail "$bin/mothership is there and is not a link; move it away and run this again"
    fi
    ln -sf "$dir/mothership" "$bin/mothership"
    chmod +x "$dir/mothership"
    say "Linked $bin/mothership"
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) say ""
           say "$bin is not on your PATH. Add this line to $(rc_file), then open a new terminal:"
           say "  export PATH=\"$bin:\$PATH\"" ;;
    esac
}

uninstall() {
    dir="$1" bin="$2" sure="$3"
    say "This removes $bin/mothership and $dir."
    say "If the watch runs as a service, run \`mothership down\` first."
    [ "$sure" = yes ] || ask_yes "Remove them?" || { say "Nothing was removed."; exit 1; }
    if [ -L "$bin/mothership" ]; then
        rm -f "$bin/mothership"
        say "Removed $bin/mothership"
    fi
    if [ -d "$dir/.git" ]; then
        if [ -n "$(git -C "$dir" status --porcelain 2>/dev/null)" ] && [ "$sure" != yes ]; then
            ask_yes "$dir has changes of your own. Remove it anyway?" || { say "$dir was kept."; exit 1; }
        fi
        rm -rf "$dir"
        say "Removed $dir"
    fi
    say "Your config, secrets and incidents are kept in ${MOTHERSHIP_HOME:-$HOME/.mothership}; remove that folder too to forget everything (rm -rf it)."
}

main() {
    [ "$(id -u)" != 0 ] || fail "run this as the user Mothership will watch from, not as root (it asks for sudo itself, later, where it needs it)"
    [ -n "${HOME:-}" ] || fail "HOME is not set"
    dir="${XDG_DATA_HOME:-$HOME/.local/share}/mothership"
    bin="$HOME/.local/bin"
    case "${1:-}" in
        --uninstall)
            sure=no
            if [ "${2:-}" = --yes ]; then sure=yes; fi
            uninstall "$dir" "$bin" "$sure"
            return ;;
        "") ;;
        *) fail "unknown option $1 (there is --uninstall, and --uninstall --yes to skip the question)" ;;
    esac
    check_tools
    fetch "${MOTHERSHIP_REPO:-$DEFAULT_REPO}" "${MOTHERSHIP_REF:-}" "$dir"
    link "$dir" "$bin"
    say ""
    say "Next:  mothership init     finds your apps, writes the config, starts the watch"
    if ask_yes "Run mothership init now?"; then
        "$bin/mothership" init </dev/tty
    fi
}

main "$@"

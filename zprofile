# Setup the PATH for pyenv binaries and shims
export PYENV_ROOT="$HOME/.pyenv"
export PATH="$PYENV_ROOT/bin:$PATH"
eval "$(/opt/homebrew/bin/brew shellenv 2> /dev/null)"
type -a pyenv > /dev/null && eval "$(pyenv init --path)"

# GitHub MCP server token, pulled from the gh CLI keychain (added 2026-06-15).
# Lives here, not in zshrc, since 2026-11-01: the Claude desktop app reads the
# login-shell environment, which skips zshrc, so the github plugin got a blank
# token and failed with "Authorization header is badly formatted".
export GITHUB_PERSONAL_ACCESS_TOKEN="$(/opt/homebrew/bin/gh auth token 2>/dev/null)"

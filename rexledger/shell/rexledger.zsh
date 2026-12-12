# Source this file from Rex's zsh startup configuration.
# Rex supplies REX_BLOCK for its native terminal blocks. Avoid installing hooks
# in an ordinary terminal or a shell running inside another terminal multiplexer.
[[ -n ${REX_BLOCK-} && -z ${TMUX-} && -z ${HERDR_PANE_ID-} ]] || return 0

[[ -z ${_REXLEDGER_LOADED-} ]] || return 0

typeset -g _REXLEDGER_BIN=${REXLEDGER_BIN:-${0:A:h:h}/bin/rexledger}
typeset -g _REXLEDGER_PENDING_COMMAND=''
typeset -g _REXLEDGER_PENDING_CWD=''
typeset -g _REXLEDGER_STARTED_AT=''

# EPOCHREALTIME is supplied by zsh/datetime and allows millisecond durations.
zmodload zsh/datetime 2>/dev/null || return 0
autoload -Uz add-zsh-hook

rexledger__preexec() {
  # The command is held in memory until the next prompt. Never print or trace it.
  _REXLEDGER_PENDING_COMMAND=$1
  _REXLEDGER_PENDING_CWD=$PWD
  _REXLEDGER_STARTED_AT=$EPOCHREALTIME
}

rexledger__precmd() {
  local exit_code=$?
  [[ -n $_REXLEDGER_STARTED_AT ]] || return 0

  local command_text=$_REXLEDGER_PENDING_COMMAND
  local command_cwd=$_REXLEDGER_PENDING_CWD
  local started_at=$_REXLEDGER_STARTED_AT
  _REXLEDGER_PENDING_COMMAND=''
  _REXLEDGER_PENDING_CWD=''
  _REXLEDGER_STARTED_AT=''

  [[ -n $command_text && -x $_REXLEDGER_BIN ]] || return 0

  local duration_ms
  duration_ms=$(LC_NUMERIC=C printf '%.0f' "$(( (EPOCHREALTIME - started_at) * 1000 ))")
  [[ $duration_ms == <-> ]] || duration_ms=0

  # Recording runs off the prompt path. The command is passed only on stdin,
  # never as an argument or in terminal output.
  printf '%s' "$command_text" | "$_REXLEDGER_BIN" record \
    --exit-code "$exit_code" --duration-ms "$duration_ms" \
    --cwd "$command_cwd" --block "$REX_BLOCK" >/dev/null 2>&1 &!
}

rexledger__recall() {
  [[ -x $_REXLEDGER_BIN ]] || return 0

  local selected
  selected=$("$_REXLEDGER_BIN" pick --query "$LBUFFER" --cwd "$PWD" 2>/dev/null) || return 0
  [[ -n $selected ]] || return 0

  BUFFER=$selected
  CURSOR=${#BUFFER}
  zle redisplay
}

add-zsh-hook preexec rexledger__preexec
add-zsh-hook precmd rexledger__precmd

if [[ -o interactive ]]; then
  zle -N rexledger-recall rexledger__recall
  bindkey "${REXLEDGER_KEY:-^G}" rexledger-recall
fi

typeset -g _REXLEDGER_LOADED=1

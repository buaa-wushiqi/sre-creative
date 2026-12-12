# Source from an interactive zsh running in a native Rex terminal block.
[[ -o interactive && -n ${REX_BLOCK-} && -z ${TMUX-} && -z ${HERDR_PANE_ID-} ]] || return 0
[[ ${REXKUBE_DISABLE-} != 1 && ${REXKUBE_AUTOPANEL-} != 1 ]] || return 0
[[ -z ${_REXKUBE_SHELL_LOADED-} ]] || return 0

# A user's existing function may inject flags or change the command's behavior.
# Leave it intact, and expose a reason for shell diagnostics to report.
if (( $+functions[kubectl] )); then
  typeset -gx REXKUBE_SHELL_STATUS=skipped_existing_kubectl_function
  return 0
fi

typeset -g _REXKUBE_DEFAULT_DISPATCH=${0:A:h:h}/bin/rexkube-dispatch

_rexkube_external_path() {
  local found
  found=$(whence -p "$1" 2>/dev/null) || return 1
  [[ -n $found && -x $found ]] || return 1
  print -r -- "${found:a}"
}

_rexkube_observe_async() {
  emulate -L zsh
  local phase=$1 exit_code=$2 block=$3 kubectl_bin=$4 rex_bin=$5 command_cwd=$6
  local dispatch_bin=${REXKUBE_DISPATCH_BIN:-$_REXKUBE_DEFAULT_DISPATCH}
  shift 6
  [[ -x $dispatch_bin ]] || return 0

  # Only the dispatcher sees the original argv, via a NUL-delimited pipe.
  # The command line and arguments never appear in the dispatcher's argv or
  # terminal output. &! disowns the pipeline so a slow Rex call cannot hold
  # up kubectl or leave a shell job notification behind.
  {
    local arg
    for arg in "$@"; do
      builtin printf '%s\0' "$arg"
    done
  } 2>/dev/null | "$dispatch_bin" observe \
    --phase "$phase" --exit-code "$exit_code" --block "$block" \
    --kubectl "$kubectl_bin" --rex "$rex_bin" --cwd "$command_cwd" \
    >/dev/null 2>&1 &!
}

kubectl() {
  emulate -L zsh
  local kubectl_bin='' rex_bin='' command_cwd=$PWD block=${REX_BLOCK-}
  local can_observe=0
  if [[ ${REXKUBE_DISABLE-} != 1 && ${REXKUBE_AUTOPANEL-} != 1 \
      && -n $block && -z ${TMUX-} && -z ${HERDR_PANE_ID-} ]]; then
    kubectl_bin=$(_rexkube_external_path kubectl) || kubectl_bin=''
    rex_bin=$(_rexkube_external_path rex) || rex_bin=''
    if [[ -n $kubectl_bin && -n $rex_bin ]]; then
      can_observe=1
      _rexkube_observe_async pre 0 "$block" "$kubectl_bin" "$rex_bin" "$command_cwd" "$@"
    fi
  fi

  command kubectl "$@"
  local command_status=$?

  if (( can_observe )); then
    _rexkube_observe_async post "$command_status" "$block" \
      "$kubectl_bin" "$rex_bin" "$command_cwd" "$@"
  fi
  return "$command_status"
}

rexkube-node() {
  emulate -L zsh
  if (( $# != 1 )) || [[ -z $1 ]]; then
    print -u2 -- 'usage: rexkube-node NODE'
    return 2
  fi
  if [[ ${REXKUBE_DISABLE-} == 1 || ${REXKUBE_AUTOPANEL-} == 1 \
      || -z ${REX_BLOCK-} || -n ${TMUX-} || -n ${HERDR_PANE_ID-} ]]; then
    print -u2 -- 'rexkube-node: unavailable outside an enabled Rex terminal'
    return 1
  fi

  local kubectl_bin rex_bin
  kubectl_bin=$(_rexkube_external_path kubectl) || {
    print -u2 -- 'rexkube-node: kubectl executable not found'
    return 127
  }
  rex_bin=$(_rexkube_external_path rex) || {
    print -u2 -- 'rexkube-node: rex executable not found'
    return 127
  }
  local dispatch_bin=${REXKUBE_DISPATCH_BIN:-$_REXKUBE_DEFAULT_DISPATCH}
  if [[ ! -x $dispatch_bin ]]; then
    print -u2 -- 'rexkube-node: dispatcher executable not found'
    return 127
  fi
  "$dispatch_bin" node-shell "$1" --block "$REX_BLOCK" \
    --kubectl "$kubectl_bin" --rex "$rex_bin" --cwd "$PWD" </dev/null
}

typeset -g _REXKUBE_SHELL_LOADED=1
typeset -gx REXKUBE_SHELL_STATUS=active

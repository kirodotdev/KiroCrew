# Kiro Crew's dock terminal starts its own zsh with ZDOTDIR set to this folder
# (terminal_zsh_prompt.py). It makes zsh say where each command starts and ends. The user's
# own ZDOTDIR is put back first, so every other start file is read, and everything zsh
# writes (history, completion cache, compiled files) lands, where it always did.
builtin typeset _kirocrew_token=${_KIROCREW_ZSH%%:*}
if [[ ${_KIROCREW_ZSH-} == *:1:* ]]; then
  builtin export ZDOTDIR=${_KIROCREW_ZSH#*:1:}
else
  builtin unset ZDOTDIR
fi
builtin unset _KIROCREW_ZSH

# Both hooks act only when zsh itself calls them: a user's `cd` may run every hook half way
# through a command. They write to the terminal, never to where the shell's output goes, and
# print nothing under `setopt xtrace`; 3 is the shell's own error output. Both return 0.

# preexec. The command's text, which zsh hands over, is not used.
_kirocrew_start() {
  {
    builtin emulate -L zsh
    (( $#funcstack == 1 )) || builtin return 0
    _kirocrew_job=$!
    # First again, so that a job a user's own precmd hook starts is not the command's. Their
    # plain `precmd` function still runs before it.
    (( ! ${precmd_functions[(Ie)_kirocrew_end]} )) ||
      precmd_functions=(_kirocrew_end ${precmd_functions:#_kirocrew_end})
    # The last start got no end: what comes next would be taken for more of it.
    (( ! _kirocrew_open )) || _kirocrew_id=
    if [[ -t 1 && -t 3 && -n $_kirocrew_id ]]; then
      builtin printf '\e]133;C;aid=%s\a' $_kirocrew_id >/dev/tty && _kirocrew_open=1
    fi
    builtin return 0
  } 3>&2 2>/dev/null
}

# precmd: also after a blank line and one zsh refused.
_kirocrew_end() {
  {
    builtin local s=$? sp=
    # Only zsh's own way to show an output with no newline at its end can be told from it,
    # and a typed line only by the line editor's paste marks.
    [[ ! -o zle || ! -o prompt_sp || ! -o prompt_cr || -n ${PROMPT_EOL_MARK+set} ]] || sp=1
    builtin emulate -L zsh
    (( $#funcstack == 1 )) || builtin return 0
    # The command changed $!, so it may have left work behind: no mark from here on. What a
    # hook starts at the prompt does not count.
    [[ -z $_kirocrew_job || $! == "$_kirocrew_job" ]] || _kirocrew_id=
    # Without the other hook a job would not be seen. Nor is there a mark before the first
    # prompt, or while the shell's own output or errors go elsewhere.
    if (( _kirocrew_ran && ${preexec_functions[(Ie)_kirocrew_start]} )) &&
      [[ -t 1 && -t 3 && -n $_kirocrew_id && -n $sp ]] &&
      [[ ${zle_bracketed_paste[2]-} == $'\e[?2004l' ]]; then
      builtin printf '\e]133;D;%s;aid=%s\a' $s $_kirocrew_id >/dev/tty && _kirocrew_open=0
    fi
    # Last again, so that what the user's own preexec hooks print is not the command's. One
    # that puts itself last after this (powerlevel10k's prints nothing) still comes behind.
    (( ! ${preexec_functions[(Ie)_kirocrew_start]} )) ||
      preexec_functions=(${preexec_functions:#_kirocrew_start} _kirocrew_start)
    _kirocrew_job= _kirocrew_ran=1
    builtin return 0
  } 3>&2 2>/dev/null
}

# The id is this shell's own and in no environment. It is said once, with the tab's token,
# before any file of the user's runs. No program is called. Without it there are no hooks.
() {
  builtin emulate -L zsh
  builtin local raw i c
  builtin typeset -g _kirocrew_id= _kirocrew_job=
  builtin typeset -gi _kirocrew_ran=0 _kirocrew_open=0
  [[ -o interactive && -n $_kirocrew_token ]] || builtin return 0
  builtin zmodload zsh/system && sysread -s 16 raw </dev/urandom || builtin return 0
  builtin setopt no_multibyte
  (( ${#raw} == 16 )) || builtin return 0
  for i in {1..16}; do
    c=$raw[i]
    _kirocrew_id+=${(L)${(l:2::0:)$(( [##16] #c ))}}
  done
  builtin printf '\e]697;KiroCrewEnd;%s;%s\a' $_kirocrew_token $_kirocrew_id >/dev/tty
  precmd_functions=(_kirocrew_end $precmd_functions)
  preexec_functions=(_kirocrew_start $preexec_functions)
} 2>/dev/null
builtin unset _kirocrew_token

if [[ -r ${ZDOTDIR-$HOME}/.zshenv || -r ${ZDOTDIR-$HOME}/.zshenv.zwc ]]; then
  builtin source -- ${ZDOTDIR-$HOME}/.zshenv
fi

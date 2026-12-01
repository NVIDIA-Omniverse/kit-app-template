#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2020-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT

set -e

# Set OMNI_REPO_ROOT early so `repo` bootstrapping can target the repository
# root when writing out Python dependencies.
export OMNI_REPO_ROOT="$( cd "$(dirname "$0")" ; pwd -P )"

# Force Python's UTF-8 Mode (PEP 540) for every interpreter launched by repo_man.
# Without this, text-mode open() defaults to locale.getpreferredencoding(), which
# can be non-UTF-8 on hosts with non-UTF-8 system locales and raises
# UnicodeDecodeError on TOML/JSON/config files containing bytes that aren't valid
# in that codepage. This env var is exported only for the duration of this script's
# child processes (the `exec` below); the parent shell is not affected.
export PYTHONUTF8=1

# By default custom caching is disabled in repo_man. But if a repo-cache.json
# caching configuration file is generated via the `repo cache` command, it's
# presence will trigger the configuration of custom caching.
if [[ -f "${OMNI_REPO_ROOT}/repo-cache.json" ]]; then
    # Read into a separate variable so PM_PACKAGES_ROOT is only replaced at the very
    # end. (A value that uses PM_PACKAGES_ROOT itself is refused below: this script
    # and the bootstrapper would each read a different value of it.)
    _repo_sh_raw=$(grep '"PM_PACKAGES_ROOT"' "${OMNI_REPO_ROOT}/repo-cache.json" | sed 's/.*"PM_PACKAGES_ROOT": "\(.*\)".*/\1/')

    # PM_PACKAGES_ROOT is present in the config file. We set this early
    # so Packman will reference our cached package repository.
    if [[ -n "${_repo_sh_raw}" ]]; then
        # Expand a leading ~ / ~user and then $NAME / ${NAME} references the
        # same way the Python bootstrapper does (os.path.expanduser, then
        # posixpath.expandvars), so both halves of the bootstrap agree on the
        # cache location. The value comes from repo-cache.json and is never run
        # through the shell, so a crafted cache file cannot execute commands:
        #  - ~ uses bash's own tilde expansion, which like expanduser reads HOME
        #    and falls back to the passwd entry when HOME is unset. ~user is
        #    looked up the same way (getpwnam), and only after the name has
        #    been checked to contain nothing but [A-Za-z0-9._-]. An all-digit
        #    name is left as written: bash would read ~0 as a directory-stack
        #    entry and getent as a UID, where expanduser looks for a user named
        #    "0". A name that is not a user is left as written, as expanduser
        #    does.
        #  - Variables are looked up with printenv, which sees the environment
        #    passed to child processes, as os.environ does: never bash-only
        #    variables such as RANDOM or this script's own temporaries, and
        #    also names bash cannot hold, such as ${MY-VAR}. Names follow
        #    expandvars: $ plus [A-Za-z0-9_]+, or anything inside ${...}. An
        #    undefined variable is left as written, as expandvars does, and so
        #    is everything from an unclosed ${ on.
        _repo_sh_rest="${_repo_sh_raw}"
        if [[ "${_repo_sh_rest}" =~ ^~([^/]*)(/.*)?$ ]]; then
            _repo_sh_name="${BASH_REMATCH[1]}"
            _repo_sh_tail="${BASH_REMATCH[2]}"
            _repo_sh_home="~${_repo_sh_name}"
            if [[ -z "${_repo_sh_name}" ]]; then
                _repo_sh_home=~
            elif [[ "${_repo_sh_name}" =~ ^[A-Za-z0-9._][A-Za-z0-9._-]*$ && ! "${_repo_sh_name}" =~ ^[0-9]+$ ]]; then
                eval "_repo_sh_home=~${_repo_sh_name}"
            fi
            # Bash leaves ~ / ~user as written when it cannot expand it.
            if [[ "${_repo_sh_home}" != "~"* ]]; then
                # As expanduser: drop the home's trailing /, and an empty result is /.
                while [[ "${_repo_sh_home}" == */ ]]; do _repo_sh_home="${_repo_sh_home%/}"; done
                _repo_sh_rest="${_repo_sh_home}${_repo_sh_tail}"
                [[ -n "${_repo_sh_rest}" ]] || _repo_sh_rest=/
            fi
        fi
        _repo_sh_out=""
        while [[ "${_repo_sh_rest}" == *'$'* ]]; do
            _repo_sh_out+="${_repo_sh_rest%%\$*}"
            _repo_sh_rest="${_repo_sh_rest#*\$}"
            if [[ "${_repo_sh_rest}" =~ ^\{([^}]*)\}(.*)$ ]] || [[ "${_repo_sh_rest}" =~ ^([A-Za-z0-9_]+)(.*)$ ]]; then
                _repo_sh_name="${BASH_REMATCH[1]}"
                _repo_sh_tail="${BASH_REMATCH[2]}"
                # The trailing x keeps a value's own trailing newlines from being
                # stripped; printenv adds exactly one newline after the value.
                if [[ -n "${_repo_sh_name}" ]] && _repo_sh_value="$(printenv -- "${_repo_sh_name}" && printf x)"; then
                    _repo_sh_value="${_repo_sh_value%x}"
                    _repo_sh_out+="${_repo_sh_value%$'\n'}"
                    _repo_sh_rest="${_repo_sh_tail}"
                    continue
                fi
                # Like expandvars, an undefined ${...} stays as written and is not scanned again,
                # so "${A$B}" keeps its inner "$B".
                if [[ "${_repo_sh_rest}" == '{'* ]]; then
                    _repo_sh_out+="\${${_repo_sh_name}}"
                    _repo_sh_rest="${_repo_sh_tail}"
                    continue
                fi
            fi
            # Like expandvars, an unclosed ${ keeps the rest of the value as written: "${A$HOME" stays.
            if [[ "${_repo_sh_rest}" == '{'* ]]; then
                _repo_sh_out+="\$${_repo_sh_rest}"
                _repo_sh_rest=""
                break
            fi
            _repo_sh_out+='$'
        done
        _repo_sh_out+="${_repo_sh_rest}"

        if [[ "${_repo_sh_out}" != /* ]]; then
            # PM_PACKAGES_ROOT is not an abs path, assumption is then
            # that it is a relative path to the repository root.
            PM_PACKAGES_ROOT="${OMNI_REPO_ROOT}/${_repo_sh_out}"
        else
            PM_PACKAGES_ROOT="${_repo_sh_out}"
        fi

        # Refuse a value that uses a variable which is set but empty, before Packman starts with the path it collapses
        # to ("$CACHE" becomes the repository root, "$CACHE/pm" and "~/pm" with an empty HOME become /pm). Same names
        # and message as _empty_variables in the bootstrapper and `repo cache clean`: $NAME as posixpath reads it
        # ([A-Za-z0-9_]) and as ntpath does ([A-Za-z0-9_-]), ${NAME}, %NAME%, and HOME for a leading ~ / ~/.
        _repo_sh_names=""
        if [[ "${_repo_sh_raw}" == "~" || "${_repo_sh_raw}" == "~/"* ]]; then
            _repo_sh_names+=$'HOME\n'
        fi
        _repo_sh_rest="${_repo_sh_raw}"
        while [[ "${_repo_sh_rest}" == *'$'* ]]; do
            _repo_sh_rest="${_repo_sh_rest#*\$}"
            if [[ "${_repo_sh_rest}" =~ ^\{([^}]*)\}(.*)$ ]]; then
                _repo_sh_names+="${BASH_REMATCH[1]}"$'\n'
                _repo_sh_rest="${BASH_REMATCH[2]}"
                continue
            fi
            if [[ "${_repo_sh_rest}" =~ ^([A-Za-z0-9_]+) ]]; then
                _repo_sh_names+="${BASH_REMATCH[1]}"$'\n'
            fi
            if [[ "${_repo_sh_rest}" =~ ^([A-Za-z0-9_-]+) ]]; then
                _repo_sh_names+="${BASH_REMATCH[1]}"$'\n'
            fi
        done
        _repo_sh_rest="${_repo_sh_raw}"
        while [[ "${_repo_sh_rest}" =~ %([^%]+)% ]]; do
            _repo_sh_names+="${BASH_REMATCH[1]}"$'\n'
            _repo_sh_rest="${_repo_sh_rest#*"${BASH_REMATCH[0]}"}"
        done
        _repo_sh_own=()
        _repo_sh_empty=()
        while IFS= read -r _repo_sh_name; do
            # Variables repo_man sets or changes itself while starting (_REPO_MAN_VARIABLES in the bootstrapper): this
            # script exports PM_PACKAGES_ROOT, the bootstrapper the others, so a value using one isn't stable.
            case "${_repo_sh_name}" in
                PM_PACKAGES_ROOT | PIP_CACHE_DIR | UV_CACHE_DIR | OMNI_REPO_ROOT | OM_PIP_CACHE | OM_UV_CACHE)
                    _repo_sh_own+=("${_repo_sh_name}")
                    ;;
            esac
            # printenv prints the value and one newline: an empty value gives just the newline.
            if [[ -n "${_repo_sh_name}" ]] && _repo_sh_value="$(printenv -- "${_repo_sh_name}" && printf x)" \
                && [[ "${_repo_sh_value}" == $'\nx' ]]; then
                _repo_sh_empty+=("${_repo_sh_name}")
            fi
        done < <(printf '%s' "${_repo_sh_names}" | LC_ALL=C sort -u)
        if (( ${#_repo_sh_own[@]} )); then
            _repo_sh_list="$(printf '%s, ' "${_repo_sh_own[@]}")"
            printf "repo-cache.json: PM_PACKAGES_ROOT ('%s') uses %s, which repo_man sets itself while starting, so the value would resolve differently at each step. Use a path relative to the repository root, or a variable of your own.\n" \
                "${_repo_sh_raw}" "${_repo_sh_list%, }" >&2
            exit 1
        fi
        if (( ${#_repo_sh_empty[@]} )); then
            _repo_sh_list="$(printf '%s, ' "${_repo_sh_empty[@]}")"
            _repo_sh_resolved="${PM_PACKAGES_ROOT}"
            [[ "${_repo_sh_resolved}" == / ]] || _repo_sh_resolved="${_repo_sh_resolved%/}"
            if (( ${#_repo_sh_empty[@]} == 1 )); then _repo_sh_verb=is; _repo_sh_them=it; else _repo_sh_verb=are; _repo_sh_them=them; fi
            printf "repo-cache.json: PM_PACKAGES_ROOT ('%s') uses %s, which %s set but empty, so it would resolve to %s. Set or unset %s, or change repo-cache.json.\n" \
                "${_repo_sh_raw}" "${_repo_sh_list%, }" "${_repo_sh_verb}" "${_repo_sh_resolved}" "${_repo_sh_them}" >&2
            exit 1
        fi
        export PM_PACKAGES_ROOT
    fi
    unset _repo_sh_raw _repo_sh_rest _repo_sh_name _repo_sh_tail _repo_sh_home _repo_sh_value _repo_sh_out \
        _repo_sh_names _repo_sh_own _repo_sh_empty _repo_sh_list _repo_sh_resolved _repo_sh_verb _repo_sh_them
fi

# Use "exec" to ensure that environment variables don't accidentally affect other processes.
exec "${OMNI_REPO_ROOT}/tools/packman/python.sh" "${OMNI_REPO_ROOT}/tools/repoman/repoman.py" "$@"

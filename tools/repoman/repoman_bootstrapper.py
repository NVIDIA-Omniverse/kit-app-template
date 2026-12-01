# SPDX-FileCopyrightText: Copyright (c) 2019-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
#

import contextlib
import json
import logging
import os
import platform
import re
import sys
from functools import lru_cache
from pathlib import Path

import packmanapi

logger = logging.getLogger(__name__)

if sys.version_info < (3, 10):  # noqa: UP036 - Keep version check for user-facing warning
    logger.warning("This version of repo_man currently requires Python 3.10 or later.")

REPO_ROOT = os.path.join(os.path.dirname(os.path.normpath(__file__)), "../..")
REPO_CACHE_FILE = os.path.join(REPO_ROOT, "repo-cache.json")


def repoman_bootstrap():
    _path_checks()
    _prep_cache_paths()
    _pull_optional_deps()
    _check_ai_skills_stale()


def _check_ai_skills_stale(repo_root: str | None = None):
    """Set ``_REPO_AI_SKILLS_STALE=1`` if installed AI skills look out of date.

    Compares the mtime of the resolved main and optional packman dep files
    against the AI skills manifest. If either deps file is newer (e.g. the
    user ran ``repo update``, switched branches, or hand-edited a deps file)
    the env var is set so ``omni.repo.man.entry`` can refresh skills after
    the tool finishes. Side-effect-only by design: returns nothing because
    the contract with ``entry.py`` is the env var.

    Lives in the bootstrapper rather than in ``repoman.py`` so that customer
    repos auto-pick-up new staleness logic via ``repo update`` (the update
    pipeline refreshes the bootstrapper but does not rewrite ``repoman.py``).

    Hygiene: any inherited ``_REPO_AI_SKILLS_STALE`` from a parent process
    is cleared before deciding. This prevents a stale value from a previous
    ``repo`` invocation in the same shell (or from an outer build wrapper)
    from triggering an unintended refresh in this one. We then make our own
    independent decision based on the local mtime check.

    Docker / container relaunch: when ``LINBUILD_EMBEDDED`` is set, we are
    running inside a re-launched build container -- the outer process will
    still run its own bootstrap and post-tool refresh after we exit, and
    that outer process operates on the same mounted repo. Skipping the
    check here avoids two refreshes touching identical files, which is
    purely wasteful in an already-slow flow.

    Cost: 1 ``os.path.exists`` + 1-2 ``isfile`` + 1-3 ``stat`` calls. No
    network, no imports beyond stdlib. Returns silently if the manifest
    doesn't exist (skills never installed) or if any check raises.
    """
    # Always start from a clean slate; never carry an inherited value forward.
    os.environ.pop("_REPO_AI_SKILLS_STALE", None)

    if os.environ.get("LINBUILD_EMBEDDED"):
        # Running inside a re-launched build container; outer process handles refresh.
        return

    if repo_root is None:
        repo_root = REPO_ROOT

    manifest_path = os.path.join(repo_root, ".repo-ai-manifest.json")
    if not os.path.exists(manifest_path):
        return  # Skills never installed -- no staleness to flag.

    try:
        manifest_mtime = os.path.getmtime(manifest_path)
        main_deps, opt_deps = _find_deps_files(repo_root)
        stale = (main_deps is not None and os.path.getmtime(main_deps) > manifest_mtime) or (
            opt_deps is not None and os.path.getmtime(opt_deps) > manifest_mtime
        )
        # Also flag stale when the manifest references files that no longer
        # exist on disk -- e.g. a fresh clone where the consumer commits the
        # manifest but gitignores the generated skill files, or any case where
        # a user has deleted a skill file by hand. One stat per manifest entry,
        # short-circuits on first miss, no network. Reading the JSON is the
        # only extra cost vs the previous mtime-only check.
        if not stale:
            try:
                with open(manifest_path, encoding="utf-8") as mf:
                    manifest = json.load(mf)
                for entry in manifest.get("files", []):
                    rel = entry.get("path")
                    if rel and not os.path.exists(os.path.join(repo_root, rel)):
                        stale = True
                        break
            except Exception as e:
                logger.debug(f"AI skills file-presence check failed (non-fatal): {e}")
        if stale:
            os.environ["_REPO_AI_SKILLS_STALE"] = "1"
    except Exception as e:
        logger.debug(f"AI skills staleness check failed (non-fatal): {e}")


def _pull_optional_deps():
    """
    Pull optional dependencies if repo-deps-<suffix> exists as determined by _opt_deps_suffix()
    """
    _, opt_deps_file = _find_deps_files(REPO_ROOT)
    if opt_deps_file is None:
        return
    deps = None
    with contextlib.suppress(packmanapi.PackmanErrorFileNotFound):
        deps = packmanapi.pull(opt_deps_file)
        for dep_path in deps.values():
            if dep_path not in sys.path:
                sys.path.append(dep_path)
    if deps is None:
        logger.debug(
            f"Failed to pull optional dependencies in {opt_deps_file}. This can be normal depending on configuration and context.",
        )


def _path_checks():
    """Check for problematic path conditions and warn appropriately."""
    cwd = os.getcwd()
    if " " in cwd:
        logger.warning(
            "Current working directory: %s contains whitespace which may cause issues with some tooling such as premake within repo_build. It is recommended to move your project to a path without spaces.",
            cwd,
        )

    # Check if current working directory is within a OneDrive folder
    if platform.system() == "Windows":
        onedrive_path = os.getenv("OneDrive")  # For personal OneDrive
        onedrive_business_path = os.getenv("OneDriveCommercial")  # For business accounts

        if not onedrive_path and not onedrive_business_path:
            # OneDrive is not installed or synced
            return

        if (onedrive_path and cwd.startswith(onedrive_path)) or (
            onedrive_business_path and cwd.startswith(onedrive_business_path)
        ):
            logger.warning(
                "Current working directory: %s appears to be within a OneDrive folder. This may cause filesystem issues with Packman linking dependencies. It is recommended to move your project outside of OneDrive.",
                cwd,
            )


def _resolve_cache_path(cache_path: str, repo_root: Path) -> Path:
    """Resolve a repo-cache.json value the way repo.sh / repo.bat do.

    Expand ~ / ~user and environment variables first; a value that is still not rooted after
    expansion is relative to the repository root. Deciding by the expanded value, rather than by
    whether the expanded directory already exists, keeps both halves of the bootstrap on one
    location for every key, including caches that have not been created yet.
    """
    expanded = Path(os.path.expandvars(os.path.expanduser(cache_path)))
    # `anchor` rather than is_absolute(): on Windows "C:x" and "\x" are rooted but not absolute. They depend on the
    # current drive or directory, so _prep_cache_paths refuses them (_drive_relative) before using this.
    return expanded if expanded.anchor else repo_root / expanded


# --- Value checks shared by omni/repo/man/cache.py and repoman_bootstrapper.py ------------------------------------
# Keep this section identical in omni/repo/man/cache.py and both repoman_bootstrapper.py copies (the bootstrapper can't
# import the package); tests/test_repo_launchers.py checks that the copies agree. repo.sh and repo.bat make the same
# checks for PM_PACKAGES_ROOT.

# Variable references os.path.expandvars substitutes. posixpath: $NAME (word characters) and ${NAME}.
# ntpath: $NAME also accepts '-', ${NAME}, and %NAME%.
_POSIX_REFERENCE = re.compile(r"\$(\w+)|\$\{([^}]*)\}", re.ASCII)
_NT_REFERENCE = re.compile(r"\$([\w-]+)|\$\{([^}]*)\}|%([^%]+)%", re.ASCII)

# Variables repo_man sets or changes itself while it starts: the launchers export PM_PACKAGES_ROOT, and the
# bootstrapper sets each cache variable and the OM_*_CACHE flags and empties OMNI_REPO_ROOT. A value that uses one
# would resolve differently in the launcher, the bootstrapper and `repo cache clean`, so it is refused everywhere.
_REPO_MAN_VARIABLES = (
    "PM_PACKAGES_ROOT",
    "PIP_CACHE_DIR",
    "UV_CACHE_DIR",
    "OMNI_REPO_ROOT",
    "OM_PIP_CACHE",
    "OM_UV_CACHE",
)


def _referenced_variables(cache_path: str) -> set:
    """Every variable name a repo-cache.json value refers to, in either platform's reference forms."""
    return {
        name
        for pattern in (_POSIX_REFERENCE, _NT_REFERENCE)
        for match in pattern.finditer(cache_path)
        for name in match.groups()
        if name
    }


def _empty_variables(cache_path: str) -> list:
    """The variables a repo-cache.json value uses that are set but empty.

    An empty variable collapses the value onto its parent ("$CACHE" becomes the repository root,
    "${CACHE}/." and "~/." with an empty HOME become /). Both platforms' reference forms are
    matched everywhere, which only makes the check more conservative. A leading ~ uses HOME
    (USERPROFILE on Windows, where ~user is derived from it too).
    """
    names = _referenced_variables(cache_path)
    if cache_path.startswith("~"):
        if os.name == "nt":
            names.add("USERPROFILE")
        elif cache_path == "~" or cache_path.startswith("~/"):
            names.add("HOME")  # ~user comes from the password database on POSIX
    return sorted(name for name in names if os.environ.get(name) == "")


def _repo_man_variables(cache_path: str) -> list:
    """The variables of _REPO_MAN_VARIABLES a repo-cache.json value uses (case-insensitively on Windows)."""
    fold = str.upper if os.name == "nt" else str
    own = {fold(name) for name in _REPO_MAN_VARIABLES}
    return sorted(name for name in _referenced_variables(cache_path) if fold(name) in own)


def _drive_relative(cache_path: str, path_type=Path):
    """The expanded value if it is rooted but not absolute, else None.

    On Windows "C:", "C:cache" and "\\cache" depend on the current drive or directory, so they don't name one location
    (and "C:" alone is the current directory). POSIX paths are never in this state. ``path_type`` lets tests check the
    Windows rules on any host (PureWindowsPath).
    """
    expanded = path_type(os.path.expandvars(os.path.expanduser(cache_path)))
    return expanded if expanded.anchor and not expanded.is_absolute() else None


def _cache_value_problem(cache: str, cache_path: str, resolved_path: Path):
    """Why a repo-cache.json value can't be used, as the message to stop with; None when it can.

    repo.sh and repo.bat stop with the same messages for PM_PACKAGES_ROOT, and `repo cache clean` refuses the same
    values. Each check looks at the value as written, so the empty-variable one also stops on a value that would land
    somewhere safe (e.g. "$HOME/cache$SUFFIX" with SUFFIX empty): stopping is the safe choice for paths every repo
    command uses.
    """
    own = _repo_man_variables(cache_path)
    if own:
        return (
            f"repo-cache.json: {cache} ({cache_path!r}) uses {', '.join(own)}, which repo_man sets itself while "
            "starting, so the value would resolve differently at each step. Use a path relative to the repository "
            "root, or a variable of your own."
        )
    empty = _empty_variables(cache_path)
    if empty:
        return (
            f"repo-cache.json: {cache} ({cache_path!r}) uses {', '.join(empty)}, which "
            f"{'is' if len(empty) == 1 else 'are'} set but empty, so it would resolve to {resolved_path}. "
            f"Set or unset {'it' if len(empty) == 1 else 'them'}, or change repo-cache.json."
        )
    drive_relative = _drive_relative(cache_path)
    if drive_relative is not None:
        return (
            f"repo-cache.json: {cache} ({cache_path!r}) resolves to {drive_relative}, which depends on the current "
            "drive or directory. Use an absolute path, or one relative to the repository root."
        )
    return None


# --- End of the shared value checks --------------------------------------------------------------------------------


def _prep_cache_paths():
    """
    There are several environment variables that repo_man can optionally set to control where various caches are placed. Each value in repo-cache.json may use ~ / ~user and environment variables; whatever is still not rooted after expanding them is relative to the repository root (see _resolve_cache_path).
    - PM_PACKAGES_ROOT: this is where Packman stores its package cache
    - PIP_CACHE_DIR: this is where pip stores its wheel cache
    - UV_CACHE_DIR: this is where uv stores its wheel and package cache

    There are several gating flags as well to prevent repo_man from using the pip/uv default cache dir envvars unless explicitly set by us.
    - OM_PIP_CACHE: gating pip cache dir flag for omni.repo.man.deps.pip_install_requirements
    - OM_UV_CACHE: gating uv cache dir flag for omni.repo.man.deps._uv_requirements_load
    """

    repo_cache_file = Path(REPO_CACHE_FILE)
    if repo_cache_file.is_file():
        # cache file is present, read it in and set environment variables.
        cache_path_data = json.loads(repo_cache_file.read_text(encoding="utf-8"))
        # resolve REPO_ROOT rather than relative path to avoid any chdir shenanigans.
        resolved_root = Path(REPO_ROOT).resolve()

        # Check and resolve every value before changing the environment below, so each one is expanded against the
        # environment this process started with, not one an earlier key already changed.
        resolved_paths = {}
        for cache, cache_path in cache_path_data.items():
            resolved_paths[cache] = _resolve_cache_path(cache_path, resolved_root)
            problem = _cache_value_problem(cache, cache_path, resolved_paths[cache])
            if problem:
                raise SystemExit(problem)

        for cache, resolved_path in resolved_paths.items():
            # Fully resolve path to avoid weird dir popping in some workflows.
            os.environ[cache] = resolved_path.resolve().as_posix()
            resolved_path.mkdir(parents=True, exist_ok=True)

            # Set repo_man breadcrumb to respect PIP_CACHE_DIR and UV_CACHE_DIR.
            # Unset OMNI_REPO_ROOT to force the caching of installed Python deps
            # in the packman cache dir.
            if cache == "PIP_CACHE_DIR":
                os.environ["OM_PIP_CACHE"] = "1"
                os.environ["OMNI_REPO_ROOT"] = ""
            elif cache == "UV_CACHE_DIR":
                os.environ["OM_UV_CACHE"] = "1"
                os.environ["OMNI_REPO_ROOT"] = ""


def _find_deps_files(repo_root):
    """Locate this repo's main and optional packman dep files.

    Resolution order, each step taking precedence over the next:

    1. ``REPO_DEPS_FILE`` and ``OPT_DEPS_FILE`` module constants on the
       running ``repoman.py`` (i.e. ``sys.modules['__main__']``). Repos that
       relocate their deps directory surface the change as module-level
       constants in their ``tools/repoman/repoman.py``; honouring those is
       how downstream consumers stay in sync without each having to teach
       us a new path.
    2. The conventional ``deps/`` directory under ``repo_root``. The
       optional file name is derived from :func:`_opt_deps_suffix` so the
       suffix stays parameter-driven from the repo's ``repo.toml``.

    Either return value may be ``None`` if the corresponding file does not
    exist on disk. ``REPO_DEPS_FILE`` / ``OPT_DEPS_FILE`` may be ``str`` or
    :class:`pathlib.Path`; both are normalised through :func:`os.fspath`.
    """
    main_path = None
    opt_path = None

    main_module = sys.modules.get("__main__")
    if main_module is not None:
        repo_deps_const = getattr(main_module, "REPO_DEPS_FILE", None)
        if repo_deps_const is not None:
            main_path = os.fspath(repo_deps_const)
        opt_deps_const = getattr(main_module, "OPT_DEPS_FILE", None)
        if opt_deps_const is not None:
            opt_path = os.fspath(opt_deps_const)

    # Fallback for the main file: the conventional ``deps/`` location.
    if main_path is None:
        main_path = os.path.join(repo_root, "deps", "repo-deps.packman.xml")

    # Fallback for the optional file: same directory as the main file,
    # filename built from the configured suffix. This handles repos that
    # only override REPO_DEPS_FILE, and repos that override neither.
    if opt_path is None:
        suffix = _opt_deps_suffix()
        deps_dir = os.path.dirname(main_path)
        opt_path = os.path.join(deps_dir, f"repo-deps-{suffix}.packman.xml")

    main_path = main_path if os.path.isfile(main_path) else None
    opt_path = opt_path if os.path.isfile(opt_path) else None
    return main_path, opt_path


@lru_cache  # Called by both _pull_optional_deps() and repoman.py's staleness check
def _opt_deps_suffix():
    """
    We want a general ability to specify an optional set of repo-tool dependencies for internal use.
    Since this config must be checked for before repo_man has been bootstrapped, accessing with toml
    is not an option. This is invoked on every tool startup, and needs to be fast, so a very simple
    load-and-search is used. No config-resolution occurs at this point.

    This is only accessed in the repoman.py entrypoint, and should not be used anywhere else.

    If this value is needed later in other contexts, it can instead be gotten from the resolved config.
    """

    opt_deps_suffix = "nv"
    repo_toml = Path(REPO_ROOT, "repo.toml")
    if repo_toml.is_file():
        # repo.toml is UTF-8 per TOML spec; do not rely on the host's preferred encoding
        # (e.g. cp932 on Japanese Windows) which would raise UnicodeDecodeError on any
        # non-ASCII byte.
        with open(repo_toml, encoding="utf-8") as f:
            for line in f.readlines():
                line = line.lstrip()
                if line.startswith("optional_deps_suffix"):
                    match = re.search(r"""optional_deps_suffix.=.['"](.+?)['"]""", line)
                    if match:
                        opt_deps_suffix = match.group(1)
                        break
    return opt_deps_suffix

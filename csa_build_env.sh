# Sourced by the ordinary macOS developer scripts. The restricted workspace
# review lane refuses native execution before making a directory.
csa_path() {
  /usr/bin/python3 -I -B -S "$CSA_PATH_HELPER" "$@"
}

csa_session() {
  local base="${TMPDIR:?An explicit temporary directory is required}"
  base="${base%/}"
  # Use Darwin's physical spelling for its standard per-user temp directory.
  case "$base" in /var/folders/*) base="/private$base" ;; esac
  csa_path check "$base" || return 1
  if [[ "$#" -gt 0 ]]; then csa_path prefix "$@" || return 1; fi
  local token
  token="$(csa_path pin "$base")" || return 1
  CSA_SESSION="$(csa_path reserve "$base" "$token" work)" || return 1
  CSA_SESSION_KEY="$(csa_path pin "$CSA_SESSION")" || return 1
  export TMPDIR="$CSA_SESSION" TMP="$CSA_SESSION" TEMP="$CSA_SESSION"
  umask 077
}

csa_fresh_child() {
  local parent="$1" purpose="$2" parent_key
  csa_path ensure "$parent" || return 1
  parent_key="$(csa_path pin "$parent")" || return 1
  csa_path reserve "$parent" "$parent_key" "$purpose"
}

csa_swift_paths() {
  local parent="${CSA_IEM_SCRATCH_PATH:-$CSA_SESSION/swiftpm}"
  csa_path match "$CSA_SESSION" "$CSA_SESSION_KEY" || return 1
  SCRATCH_PATH="$(csa_fresh_child "$parent" build)" || return 1
  SCRATCH_KEY="$(csa_path pin "$SCRATCH_PATH")" || return 1
  export HOME="$CSA_SESSION/home" CFFIXED_USER_HOME="$CSA_SESSION/home"
  export XDG_CACHE_HOME="$CSA_SESSION/cache"
  export CLANG_MODULE_CACHE_PATH="$CSA_SESSION/clang"
  export SWIFT_MODULECACHE_PATH="$CSA_SESSION/modules"
  export SWIFTPM_MODULECACHE_OVERRIDE="$CSA_SESSION/modules"
  csa_path ensure "$HOME" "$XDG_CACHE_HOME" "$CLANG_MODULE_CACHE_PATH" "$SWIFT_MODULECACHE_PATH" || return 1
  CSA_SWIFT_FLAGS=(--scratch-path "$SCRATCH_PATH" --cache-path "$CSA_SESSION/packages"
    --config-path "$CSA_SESSION/config" --security-path "$CSA_SESSION/security")
}

csa_swift_recheck() {
  csa_path match "$CSA_SESSION" "$CSA_SESSION_KEY" &&
    csa_path match "$SCRATCH_PATH" "$SCRATCH_KEY" &&
    csa_path check "$HOME" "$XDG_CACHE_HOME" "$CLANG_MODULE_CACHE_PATH" "$SWIFT_MODULECACHE_PATH"
}

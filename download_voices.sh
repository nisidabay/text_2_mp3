#!/usr/bin/env bash
# Download Mimic3 voice files from HuggingFace with SHA-256 verification.
#
# Usage:
#   ./download_voices.sh              # download all voices used by the app
#   ./download_voices.sh en_US        # download one language
#   ./download_voices.sh --dest DIR   # install under a custom voices root
#
# Voices are installed under:
#   $VOICE_ROOT/<voice>/            (default: ~/.local/share/mycroft/mimic3/voices)

set -euo pipefail

VOICE_ROOT="${HOME}/.local/share/mycroft/mimic3/voices"
BASE_URL="https://huggingface.co/mukowaty/mimic3-voices/resolve/main/voices"

# Languages the application exposes in its picker (see LANGUAGE_MAP).
ALL_LANGUAGES=(en_US es_ES it_IT)

# Voice directory -> "<voice dir>|<sha256 config.json>|<sha256 generator.onnx>|<sha256 phonemes.txt>"
# Checksums are the upstream LFS OIDs from the HuggingFace model repo.
declare -A VOICES=(
    ["en_US/hifi-tts_low"]="d0e554c11de622cdce0c42156fa9a36e4acf91602a27a412e842eb397f1495b0|45983e12395beadf7527cf5a043b52c93368f753d21c411ee103a7496c9190cb|8f9c3e6ced14d7fc5426e4e1bc7f7cc1037a20a645ca34110abcb76148fa8bfd"
    ["es_ES/m-ailabs_low"]="b0ba5fc29e2012f6bb6964aa9e5ff436ff792c475baaad7a71a759b0c9d56a14|4325c927d70cffd4f7d2d08e51b12f6077af0f2c2d60d97d00e1f6a01afb2d7d|75cff0a67bf04c4dcede90ef061e893f6faec9fff10a91a7b30f9398022c1621"
    ["it_IT/mls_low"]="683018301566fbf81657b8830a50fb0ad9bb7e00449c6b6ecd7218e21de14830|98125e13d9809353c723d5800a717b57ead070f76875dc1024cd60129e63ac69|282837161676bffa5b304cbb878eace1c8da670a46e08e8e800515f924ecfde3"
)

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info() { echo -e "${GREEN}[INFO]${NC}  $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC}  $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        shasum -a 256 "$1" | awk '{print $1}'
    fi
}

# Download one file and verify it. Returns non-zero on failure.
fetch_verified() {
    local url="$1" dest="$2" expected="$3" label="$4"

    if ! curl -fL --retry 3 --retry-delay 2 -o "$dest" "$url"; then
        error "Download failed: $label"
        rm -f "$dest"
        return 1
    fi

    local actual
    actual="$(sha256_of "$dest")"
    if [[ "$actual" != "$expected" ]]; then
        error "Checksum mismatch for $label"
        echo "        expected: $expected"
        echo "        got:      $actual"
        rm -f "$dest"
        return 1
    fi
    return 0
}

# Install a single voice. Skips the download when files already verify.
install_voice() {
    local voice="$1"
    local dir="$VOICE_ROOT/$voice"
    local spec="${VOICES[$voice]:-}"
    local members

    if [[ -z "$spec" ]]; then
        error "Unknown voice: $voice"
        return 1
    fi

    IFS='|' read -r ck_config ck_onnx ck_phonemes <<< "$spec"
    mkdir -p "$dir"

    info "Voice $voice"

    # Verify-then-skip: re-running is cheap and self-healing.
    local need=()
    local f
    for f in config.json generator.onnx phonemes.txt; do
        local want
        case "$f" in
            config.json)    want="$ck_config" ;;
            generator.onnx) want="$ck_onnx" ;;
            phonemes.txt)   want="$ck_phonemes" ;;
        esac
        if [[ -f "$dir/$f" ]] && [[ "$(sha256_of "$dir/$f")" == "$want" ]]; then
            continue
        fi
        need+=("$f")
    done

    if [[ ${#need[@]} -eq 0 ]]; then
        info "  already present and verified"
        return 0
    fi

    for f in "${need[@]}"; do
        local want
        case "$f" in
            config.json)    want="$ck_config" ;;
            generator.onnx) want="$ck_onnx" ;;
            phonemes.txt)   want="$ck_phonemes" ;;
        esac
        if [[ "$f" == "generator.onnx" ]]; then
            info "  downloading generator.onnx (~73 MB)..."
        else
            info "  downloading $f..."
        fi
        fetch_verified "$BASE_URL/$voice/$f" "$dir/$f" "$want" "$voice/$f" \
            || { error "  could not install $f"; return 1; }
        info "  $f verified"
    done
    return 0
}

main() {
    local -a requested=()
    local explicit=0
    local lang

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dest)
                [[ $# -ge 2 ]] || { error "--dest needs a directory"; exit 2; }
                VOICE_ROOT="$2"; shift 2 ;;
            -h|--help)
                sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
            -*)
                error "Unknown option: $1"; exit 2 ;;
            *)
                # First positional arg drops the "all languages" default;
                # subsequent ones accumulate instead of replacing it.
                if [[ $explicit -eq 0 ]]; then
                    requested=(); explicit=1
                fi
                requested+=("$1"); shift ;;
        esac
    done

    if [[ ${#requested[@]} -eq 0 ]]; then
        requested=("${ALL_LANGUAGES[@]}")
    fi

    info "Installing voices into: $VOICE_ROOT"
    echo ""

    local failed=0

    # Expand each requested language prefix to its configured voice(s).
    local -a targets=()
    for lang in "${requested[@]}"; do
        local matched=0
        for voice in "${!VOICES[@]}"; do
            if [[ "$voice" == "$lang" ]] || [[ "$voice" == "$lang"/* ]]; then
                targets+=("$voice"); matched=1
            fi
        done
        if [[ $matched -eq 0 ]]; then
            error "No configured voice matches '$lang'"
            failed=1
        fi
    done

    for voice in "${targets[@]}"; do
        install_voice "$voice" || failed=1
        echo ""
    done

    if [[ $failed -ne 0 ]]; then
        error "Some voices could not be installed."
        exit 1
    fi

    info "All requested voices installed and verified."
}

main "$@"
